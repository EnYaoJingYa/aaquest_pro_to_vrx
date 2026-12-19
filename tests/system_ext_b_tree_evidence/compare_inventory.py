"""Pure comparison of synthetic ordinary tree evidence, never an image verifier."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

PART = re.compile(r"[A-Za-z0-9._+@-]{1,80}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
MODE = re.compile(r"0[0-7]{3}\Z")
USER_XATTR = re.compile(r"user\.[A-Za-z0-9_.-]{1,80}\Z")
RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}
MAX_ENTRIES = 20_000


@dataclass(frozen=True)
class Comparison:
    """Result for the supplied synthetic rows, not evidence of complete real images."""

    supplied_rows_match: bool
    reason: str
    matched_entries: int = 0
    writer_authorized: bool = False


class _Invalid(ValueError):
    pass


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise _Invalid(reason)


def _record(value: object, keys: set[str], reason: str) -> dict:
    _require(type(value) is dict and set(value) == keys, reason)
    return value


def _string(pattern: re.Pattern, value: object) -> bool:
    return type(value) is str and bool(pattern.fullmatch(value))


def _uint(value: object, maximum: int = (1 << 63) - 1) -> bool:
    return type(value) is int and 0 <= value <= maximum


def _part(value: str) -> bool:
    return (bool(PART.fullmatch(value)) and value not in (".", "..")
            and not value.endswith(".") and value.split(".", 1)[0].upper() not in RESERVED)


def _path(value: object) -> str:
    _require(type(value) is str and 0 < len(value) <= 240, "noncanonical_path")
    _require(all(_part(part) for part in value.split("/")), "noncanonical_path")
    return value


def _symlink_target(path: str, target: object) -> tuple[str, str]:
    _require(type(target) is str and 0 < len(target) <= 240, "unreviewed_symlink_target")
    parts = path.split("/")[:-1]
    for part in target.split("/"):
        if part == "..":
            _require(bool(parts), "unreviewed_symlink_target")
            parts.pop()
        else:
            _require(_part(part), "unreviewed_symlink_target")
            parts.append(part)
    _require(bool(parts), "unreviewed_symlink_target")
    return target, "/".join(parts)


def _metadata(value: object) -> tuple:
    item = _record(value, {"mode", "uid", "gid", "timestamps_ns", "user_xattr_sha256"}, "unreviewed_metadata")
    _require(_string(MODE, item["mode"]), "unreviewed_metadata")
    _require(all(_uint(item[key], (1 << 32) - 1) for key in ("uid", "gid")), "unreviewed_metadata")
    times = _record(item["timestamps_ns"], {"mtime", "ctime", "birthtime"}, "unreviewed_timestamp_coverage")
    _require(all(_uint(time) for time in times.values()), "unreviewed_timestamp_coverage")
    attrs = item["user_xattr_sha256"]
    _require(type(attrs) is dict and len(attrs) <= 32, "unreviewed_attribute_coverage")
    for name, digest in attrs.items():
        _require(_string(USER_XATTR, name) and _string(SHA256, digest), "unreviewed_attribute_coverage")
    return item["mode"], item["uid"], item["gid"], tuple(sorted(times.items())), tuple(sorted(attrs.items()))


def _approvals(value: object) -> dict[str, tuple[int, str, str]]:
    _require(type(value) is list and len(value) <= MAX_ENTRIES, "invalid_prebuilt_authorizations")
    result = {}
    folded = set()
    for record in value:
        entry = _record(record, {"path", "bytes", "sha256", "approval_receipt_sha256"},
                        "invalid_prebuilt_authorizations")
        path = _path(entry["path"])
        n, digest, approval = (entry[key] for key in ("bytes", "sha256", "approval_receipt_sha256"))
        _require(path.casefold() not in folded and _uint(n) and _string(SHA256, digest)
                 and _string(SHA256, approval), "invalid_prebuilt_authorizations")
        folded.add(path.casefold())
        result[path] = n, digest, approval
    return result


def _origin(value: object, kind: str) -> tuple[str, str, str]:
    origin = _record(value, {"kind", "action", "receipt_sha256"}, "unreviewed_provenance")
    source, action, receipt = (origin[key] for key in ("kind", "action", "receipt_sha256"))
    ordinary_actions = {
        "file": ("build_from_source_add", "build_from_source_replace"),
        "directory": ("materialize_reviewed_directory",),
        "symlink": ("materialize_reviewed_symlink",),
    }
    _require(type(source) is str and type(action) is str, "unreviewed_provenance")
    valid = (
        (source == "SOURCE" and action in ordinary_actions[kind])
        or (source == "STOCK" and action == "keep_locked_stock")
        or (kind == "file" and source == "PREBUILT" and action == "retain_exact_prebuilt")
    )
    _require(valid and _string(SHA256, receipt), "unreviewed_provenance")
    return source, action, receipt


def _inventory(value: object, role: str, approvals: dict) -> tuple[tuple, dict, set]:
    outer = _record(value, {"schema_version", "scope", "role", "root_metadata", "entries"}, "unreviewed_inventory")
    _require(type(outer["schema_version"]) is int and outer["schema_version"] == 1
             and outer["scope"] == "synthetic_complete_ordinary_tree" and outer["role"] == role,
             "unreviewed_inventory")
    records = outer["entries"]
    _require(type(records) is list and 0 < len(records) <= MAX_ENTRIES, "unreviewed_inventory")
    root = _metadata(outer["root_metadata"])
    members, targets, linked = {}, {}, defaultdict(list)
    folded, retained = set(), set()
    common = {"path", "kind", "review", "metadata", "origin"}
    expected_fields = {
        "file": common | {"bytes", "sha256", "hardlink_group"},
        "directory": common,
        "symlink": common | {"target"},
    }
    for record in records:
        _require(type(record) is dict and record.get("review") == "ordinary_reviewed", "unreviewed_member")
        kind = record.get("kind")
        _require(type(kind) is str and kind in expected_fields, "unreviewed_member_kind")
        entry = _record(record, expected_fields[kind], "unreviewed_member_fields")
        path = _path(entry["path"])
        _require(path.casefold() not in folded, "duplicate_or_path_alias")
        folded.add(path.casefold())
        metadata = _metadata(entry["metadata"])
        source, action, receipt = _origin(entry["origin"], kind)
        if source == "PREBUILT":
            _require(approvals.get(path) == (entry["bytes"], entry["sha256"], receipt),
                     "prebuilt_identity_not_authorized")
            retained.add(path)
        else:
            _require(path not in approvals, "required_prebuilt_provenance_changed")
        if kind == "file":
            n, digest, group = (entry[key] for key in ("bytes", "sha256", "hardlink_group"))
            _require(_uint(n) and _string(SHA256, digest), "unreviewed_file_identity")
            if group is not None:
                _require(_string(PART, group), "unreviewed_hardlink_membership")
                linked[group].append((path, n, digest, metadata, source))
            payload = (n, digest)
        elif kind == "symlink":
            text, resolved = _symlink_target(path, entry["target"])
            targets[path] = resolved
            payload = (text, resolved)
        else:
            payload = ()
        members[path] = kind, metadata, (source, action, receipt), payload
    _require(retained == set(approvals), "required_prebuilt_member_missing")
    for path in members:
        parent, has_parent, _ = path.rpartition("/")
        if has_parent:
            _require(parent in members and members[parent][0] == "directory", "uncovered_parent_directory")
    for target in targets.values():
        _require(target in members and members[target][0] in ("directory", "file"), "unreviewed_symlink_target")
    groups = set()
    for entries in linked.values():
        _require(len(entries) >= 2 and all(entry[1:] == entries[0][1:] for entry in entries),
                 "unreviewed_hardlink_membership")
        groups.add(frozenset(entry[0] for entry in entries))
    return root, members, groups


def compare_inventories(expected: object, projected: object, authorized_prebuilts: object) -> Comparison:
    """Compare reviewed synthetic evidence and require external exact prebuilt authorizations.

    The caller supplies materialized metadata. A match does not establish the provenance or
    completeness of a real producer, open protected metadata, or authorize assembly.
    """
    try:
        approvals = _approvals(authorized_prebuilts)
        expected_root, expected_members, expected_links = _inventory(expected, "expected", approvals)
        new_root, new_members, new_links = _inventory(projected, "projected", approvals)
        if expected_members.keys() != new_members.keys():
            return Comparison(False, "relative_path_inventory_differs")
        if expected_root != new_root or expected_members != new_members:
            return Comparison(False, "member_identity_metadata_or_provenance_differs")
        if expected_links != new_links:
            return Comparison(False, "hardlink_topology_differs")
        return Comparison(True, "supplied_synthetic_rows_only", len(expected_members))
    except _Invalid as error:
        return Comparison(False, str(error))
