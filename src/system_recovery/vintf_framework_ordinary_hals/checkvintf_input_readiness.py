"""Presence gate for an isolated ordinary checkvintf bundle, not a verifier."""

import argparse
import hashlib
import json
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Callable

PROJECT = Path(__file__).resolve().parents[3]
PARTITIONS = ("system", "system_ext", "product", "vendor", "odm")
FRAMEWORK_PARTITIONS = ("system", "system_ext", "product")
DEVICE_PARTITIONS = ("vendor", "odm")
PROPERTIES = (
    "ro.product.first_api_level",
    "ro.boot.product.hardware.sku",
    "ro.boot.product.vendor.sku",
)
SCHEMA = "ordinary-checkvintf-bundle-v1"
SCOPE = "same_candidate_ordinary_framework_and_device"
CHECKER_PATH = "toolchain/vintf/checkvintf.exe"
WINDOWS_HOST = "windows-x86_64"
LINUX_HOST = "linux-x86_64"
LINUX_RECORD = "metadata/checkvintf-linux-provenance.json"
LINUX_RECORD_SCHEMA = "aosp-checkvintf-linux-provenance-v1"
EXT_BYTES = 530
EXT_PIN = "8590e03bf1a8b2248c12fa7c06d56848305fd90b02f165813d745d977f99c7c1"
MAX_JSON = 64 * 1024
SHA = re.compile(r"[0-9a-f]{64}", re.ASCII)
SAFE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,47}", re.ASCII)
SKU = re.compile(r"[A-Za-z0-9_.-]{0,64}", re.ASCII)
BUILD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,95}", re.ASCII)
KERNEL = re.compile(r"\d+\.\d+\.\d+[A-Za-z0-9_.+-]{0,96}", re.ASCII)
MATRIX_NAME = re.compile(r"compatibility_matrix(?:\.[A-Za-z0-9_-]+)*\.xml", re.ASCII)
XML_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}\.xml", re.ASCII)
ROOT_FIELDS = {
    "schema", "scope", "candidate_id", "partitions", "matrices", "properties", "kernel", "apex", "checker",
}
FILE_FIELDS = {"path", "bytes", "sha256", "candidate_id"}
Probe = Callable[[str, str], int]
LinuxRecord = Callable[[dict], bytes]
AOSP_RELEASE = re.compile(r"android-(?:(?:platform|security)-)?12\.[01]\.0_r[1-9][0-9]*", re.ASCII)


class InputError(ValueError):
    """Report an expected, sanitized staging error."""


def _obj(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _candidate_id(value: object) -> bool:
    return isinstance(value, str) and SAFE_ID.fullmatch(value) is not None and not value.endswith("-")


def _sha(value: object) -> bool:
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def _name(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _path_parts(value: object) -> tuple[str, ...]:
    if not isinstance(value, str) or not (1 <= len(value) <= 255) or "\\" in value or ":" in value:
        return ()
    parts = value.split("/")
    if any(part in {"", ".", ".."} or part.endswith((".", " ")) for part in parts):
        return ()
    if any(re.fullmatch(r"[A-Za-z0-9_.-]+", part, re.ASCII) is None for part in parts):
        return ()
    return tuple(parts)


def _fragment_path(path: object, partition: str) -> bool:
    parts = _path_parts(path)
    return len(parts) == 5 and parts[:4] == (partition, "etc", "vintf", "manifest") and _name(parts[4], XML_NAME)


def _matrix_path(path: object, family: tuple[str, ...]) -> bool:
    parts = _path_parts(path)
    return (
        len(parts) == 4
        and parts[0] in family
        and parts[1:3] == ("etc", "vintf")
        and _name(parts[3], MATRIX_NAME)
    )


def _apex_fragment_path(path: object) -> bool:
    parts = _path_parts(path)
    return (
        len(parts) == 5
        and parts[0] == "apex"
        and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", parts[1], re.ASCII))
        and parts[2:4] == ("etc", "vintf")
        and _name(parts[4], XML_NAME)
    )


def _linux_record_matches(data: bytes, file_pin: dict, build_id: object) -> bool:
    """Validate the explicitly pinned evidence record, not a binary or a Linux host."""
    if (
        not isinstance(data, bytes)
        or len(data) != file_pin.get("bytes")
        or len(data) > MAX_JSON
        or hashlib.sha256(data).hexdigest() != file_pin.get("sha256")
    ):
        return False
    obj = _obj(json.loads(data, object_pairs_hook=_json_pairs))
    if (
        set(obj) != {"schema", "host", "release_tag", "build_id", "source", "binary"}
        or obj.get("schema") != LINUX_RECORD_SCHEMA
        or obj.get("host") != LINUX_HOST
        or obj.get("build_id") != build_id
        or not _name(obj.get("release_tag"), AOSP_RELEASE)
    ):
        return False
    source = _obj(obj.get("source"))
    binary = _obj(obj.get("binary"))
    size = binary.get("bytes")
    if set(binary) != {"member", "bytes", "sha256"} or type(size) is not int or not 0 < size <= (128 << 20):
        return False
    if not _sha(binary.get("sha256")):
        return False
    if source.get("kind") == "aosp_ci_otatools":
        return (
            set(source) == {"kind", "branch", "ci_build_id", "target", "archive_sha256"}
            and _name(source.get("branch"), BUILD)
            and _name(source.get("target"), BUILD)
            and _name(source.get("ci_build_id"), re.compile(r"[1-9][0-9]{0,15}", re.ASCII))
            and source.get("ci_build_id") == build_id
            and _sha(source.get("archive_sha256"))
            and binary.get("member") == "bin/checkvintf"
        )
    if source.get("kind") == "aosp_tagged_host_build":
        return (
            set(source) == {"kind", "repo_manifest_sha256", "host_toolchain_sha256", "build_receipt_sha256"}
            and all(_sha(source.get(k)) for k in set(source) - {"kind"})
            and binary.get("member") == "out/host/linux-x86/bin/checkvintf"
        )
    return False


def check_bundle(
    value: object, expected_id: str, probe: Probe, *, linux_record: LinuxRecord | None = None
) -> dict:
    """Check shape and local file presence; never parse XML or run the checker."""
    errors: list[str] = []
    paths: set[tuple[str, str]] = set()
    counts: dict[str, int] = {}
    root = _obj(value)

    def file(label: str, item: object, accept: Callable[[object], bool], area: str = "bundle") -> bool:
        rec = _obj(item)
        path, size = rec.get("path"), rec.get("bytes")
        if (
            set(rec) != FILE_FIELDS
            or rec.get("candidate_id") != expected_id
            or not _sha(rec.get("sha256"))
            or type(size) is not int
            or not 0 < size <= (128 << 20)
            or not isinstance(path, str)
            or not accept(path)
        ):
            errors.append(f"{label}: invalid or missing scoped file descriptor")
            return False
        idx = (area, path.casefold())
        if idx in paths:
            errors.append(f"{label}: duplicate path")
            return False
        paths.add(idx)
        try:
            actual = probe(area, path)
        except (OSError, InputError):
            errors.append(f"{label}: missing or nonregular local file")
            return False
        if actual != size:
            errors.append(f"{label}: file size differs from declared pin")
            return False
        counts[label.split("[", 1)[0]] = counts.get(label.split("[", 1)[0], 0) + 1
        return True

    def files(
        label: str, items: object, accept: Callable[[object], bool], *, required: bool, max_count: int = 64
    ) -> None:
        if not isinstance(items, list) or not int(required) <= len(items) <= max_count:
            errors.append(f"{label}: required scoped list or explicit empty inventory is missing")
            return
        for index, entry in enumerate(items):
            file(f"{label}[{index}]", entry, accept)

    if (
        set(root) != ROOT_FIELDS
        or root.get("schema") != SCHEMA
        or root.get("scope") != SCOPE
        or root.get("candidate_id") != expected_id
        or not _candidate_id(expected_id)
    ):
        return _result(["bundle: schema, scope, field set, or candidate identity differs"], {})

    parts = _obj(root.get("partitions"))
    if set(parts) != set(PARTITIONS):
        errors.append("partitions: exactly five receipts are required")
    for partition in PARTITIONS:
        part = _obj(parts.get(partition))
        if set(part) != {"manifest", "fragments"}:
            errors.append(f"{partition}: manifest and explicit fragment inventory required")
        expected_path = f"{partition}/etc/vintf/manifest.xml"
        item = part.get("manifest")
        if partition == "system_ext":
            rec = _obj(item)
            if rec.get("sha256") != EXT_PIN or rec.get("bytes") != EXT_BYTES:
                errors.append("system_ext: declared manifest differs from the reviewed ordinary candidate")
        file(f"{partition}.manifest", item, lambda path, expected=expected_path: path == expected)
        files(
            f"{partition}.fragments",
            part.get("fragments"),
            lambda path, current=partition: _fragment_path(path, current),
            required=False,
        )

    matrices = _obj(root.get("matrices"))
    if set(matrices) != {"framework", "device"}:
        errors.append("matrices: both framework and device groups are required")
    files(
        "matrices.framework",
        matrices.get("framework"),
        lambda path: _matrix_path(path, FRAMEWORK_PARTITIONS),
        required=True,
    )
    files(
        "matrices.device",
        matrices.get("device"),
        lambda path: _matrix_path(path, DEVICE_PARTITIONS),
        required=True,
    )

    props = _obj(root.get("properties"))
    if set(props) != set(PROPERTIES):
        errors.append("properties: first API and both explicitly sourced SKU properties are required")
    for key in PROPERTIES:
        prop = _obj(props.get(key))
        raw = prop.get("value")
        if key == PROPERTIES[0]:
            valid_value = type(raw) is int and 1 <= raw <= 99
        else:
            valid_value = _name(raw, SKU)  # An empty, explicitly sourced SKU is not an absent key.
        if (
            set(prop) != {"value", "source_receipt_sha256", "candidate_id"}
            or prop.get("candidate_id") != expected_id
            or not _sha(prop.get("source_receipt_sha256"))
            or not valid_value
        ):
            errors.append(f"{key}: missing or unbound metadata")

    kernel = _obj(root.get("kernel"))
    if (
        set(kernel) != {"version", "config", "source_receipt_sha256", "candidate_id"}
        or kernel.get("candidate_id") != expected_id
        or not _name(kernel.get("version"), KERNEL)
        or not _sha(kernel.get("source_receipt_sha256"))
    ):
        errors.append("kernel: checked-in version, config, and candidate-bound source pin required")
    file("kernel.config", kernel.get("config"), lambda path: path == "metadata/kernel.config")

    apex = _obj(root.get("apex"))
    if (
        set(apex) != {"active_selection", "fragments", "source_receipt_sha256", "candidate_id"}
        or apex.get("candidate_id") != expected_id
        or not _sha(apex.get("source_receipt_sha256"))
    ):
        errors.append("apex: active selection and candidate-bound source pin required")
    file("apex.selection", apex.get("active_selection"), lambda path: path == "apex/apex-info-list.xml")
    files("apex.fragments", apex.get("fragments"), _apex_fragment_path, required=False)

    checker = _obj(root.get("checker"))
    host = checker.get("host")
    build_id = checker.get("build_id")
    linux_evidence_valid = False
    windows_file_present = False
    if host == WINDOWS_HOST:
        if set(checker) != {"host", "binary", "build_id"} or not _name(build_id, BUILD):
            errors.append("checker: locally pinned Windows build ID and binary descriptor required")
        windows_file_present = file(
            "checker.binary", checker.get("binary"), lambda path: path == CHECKER_PATH, area="project"
        )
    elif host == LINUX_HOST:
        if set(checker) != {"host", "provenance", "build_id"} or not _name(build_id, BUILD):
            errors.append("checker: Linux host build ID and separate pinned provenance descriptor required")
        elif linux_record is None:
            errors.append("checker.linux_provenance: separate authorization required to consult its record")
        else:
            item = _obj(checker.get("provenance"))
            size = item.get("bytes")
            if type(size) is not int or not 0 < size <= MAX_JSON:
                errors.append("checker.linux_provenance: size must be within the descriptor cap")
            elif file("checker.linux_provenance", item, lambda path: path == LINUX_RECORD):
                try:
                    linux_evidence_valid = _linux_record_matches(linux_record(item), item, build_id)
                except (OSError, InputError, ValueError, UnicodeError, RecursionError):
                    linux_evidence_valid = False
                if not linux_evidence_valid:
                    errors.append("checker.linux_provenance: record identity or ordinary AOSP source is invalid")
    else:
        errors.append("checker: explicitly select Windows local file or separately approved Linux provenance")
    return _result(
        errors,
        counts,
        checked_host=host if host in (WINDOWS_HOST, LINUX_HOST) else None,
        linux_evidence_valid=linux_evidence_valid,
        windows_file_present=windows_file_present,
    )


def _result(
    errors: list[str],
    counts: dict[str, int],
    *,
    checked_host: str | None = None,
    linux_evidence_valid: bool = False,
    windows_file_present: bool = False,
) -> dict:
    if errors:
        status = "blocked_inputs"
    elif checked_host == LINUX_HOST:
        status = "blocked_linux_host_availability_unverified"
    else:
        status = "input_presence_only_content_unverified"
    return {
        "status": status,
        "errors": errors,
        "metadata_files_present": counts,
        "checker_host_kind": checked_host,
        "windows_checker_file_present": windows_file_present,
        "linux_provenance_record_pin_verified": linux_evidence_valid,
        "checker_host_availability_verified": False,
        "declared_file_hashes_recomputed": False,
        "xml_contents_read": False,
        "checker_executed": False,
        "vintf_compatible": None,
    }


def _regular(root: Path, relative: str) -> Path:
    """Reject traversal, aliasing, and every reparse point inside the selected root."""
    parts = _path_parts(relative)
    if not parts:
        raise InputError("invalid scoped relative path")
    path = root
    base = path.lstat()
    if not stat.S_ISDIR(base.st_mode) or getattr(base, "st_file_attributes", 0) & 1024:
        raise InputError("nonregular root")
    for index, part in enumerate(parts):
        path = path / part
        info = path.lstat()
        expected = stat.S_ISREG if index == len(parts) - 1 else stat.S_ISDIR
        if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise InputError("nonregular member")
    return path


def _file_identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _json_pairs(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for name, content in pairs:
        if name in result:
            raise InputError("duplicate JSON name")
        result[name] = content
    return result


def _read_pinned_json(path: Path) -> bytes:
    """Read only the explicitly selected bounded descriptor, not bundle payloads."""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or getattr(before, "st_file_attributes", 0) & 1024:
        raise InputError("nonregular descriptor")
    if not 0 < before.st_size <= MAX_JSON:
        raise InputError("descriptor over size limit")
    fingerprint = _file_identity(before)
    with path.open("rb") as source:
        if _file_identity(os.fstat(source.fileno())) != fingerprint:
            raise InputError("descriptor changed before reading")
        data = source.read(MAX_JSON + 1)
        if (
            _file_identity(os.fstat(source.fileno())) != fingerprint
            or _file_identity(path.lstat()) != fingerprint
            or len(data) != before.st_size
        ):
            raise InputError("descriptor changed while reading")
    return data


def main(argv: list[str] | None = None) -> int:
    """Read one explicit bundle descriptor and report readiness, never compatibility."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--bundle-id", required=True)
    parser.add_argument(
        "--allow-linux-provenance",
        action="store_true",
        help="consult just the separately authorized pinned local JSON record, not a Linux host",
    )
    args = parser.parse_args(argv)
    if not _candidate_id(args.bundle_id):
        parser.error("bundle ID must use a bounded lowercase local run name")
    base = f"out/vintf-framework-ordinary/{args.bundle_id}/checkvintf-inputs"
    try:
        pin = _regular(PROJECT, f"{base}/bundle.json")
        candidate = json.loads(_read_pinned_json(pin), object_pairs_hook=_json_pairs)

        def probe(area: str, relative: str) -> int:
            joined = f"{base}/{relative}" if area == "bundle" else relative
            return _regular(PROJECT, joined).lstat().st_size

        def read_linux_record(item: dict) -> bytes:
            if item.get("path") != LINUX_RECORD:
                raise InputError("non-scoped Linux evidence")
            return _read_pinned_json(_regular(PROJECT, f"{base}/{LINUX_RECORD}"))

        result = check_bundle(
            candidate, args.bundle_id, probe, linux_record=read_linux_record if args.allow_linux_provenance else None
        )
    except (OSError, InputError, ValueError, UnicodeError, RecursionError):
        result = _result(["the scoped ordinary bundle descriptor is unavailable or invalid"], {})
    print(json.dumps(result, sort_keys=True))
    if result["status"] == "blocked_inputs":
        return 2
    if result["status"] == "blocked_linux_host_availability_unverified":
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
