"""Compare offline artifacts to independent read-only active-slot reference measurements."""
from __future__ import annotations

import argparse
import json
import re
import stat
from pathlib import Path
from typing import Any

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from active_slot_coverage import partition_label, validate_geometry, validate_inventory
from verify_package_images import _hash_file, _unique_object

EVIDENCE_TYPE = "independent_read_only_active_slot_measurements"
SCOPES = ("raw_logical", "raw_payload_prefix", "filesystem")
FS_FORMAT = "canonical_fs_tree_v1"
REPARSE_POINT = 0x400
SLOTS = ("_a", "_b")


def _identity(record: Any, with_format: bool = False) -> tuple[str, int]:
    fields = {"sha256", "bytes", "format"} if with_format else {"sha256", "bytes"}
    if not isinstance(record, dict) or set(record) != fields:
        raise ValueError("Invalid or unavailable comparison measurement")
    digest, size = record["sha256"], record["bytes"]
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-fA-F]{64}", digest) is None:
        raise ValueError("Invalid SHA-256 measurement")
    if type(size) is not int or size <= 0:
        raise ValueError("Invalid measurement byte length")
    if with_format and record["format"] != FS_FORMAT:
        raise ValueError(f"Filesystem manifest must use {FS_FORMAT}")
    return digest.lower(), size


def _label(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,31}", value) is not None


def _file(path: Path) -> Path:
    """Do not treat a link, special resource or missing file as an artifact."""
    metadata = path.lstat()
    if (not stat.S_ISREG(metadata.st_mode)
            or getattr(metadata, "st_file_attributes", 0) & REPARSE_POINT):
        raise ValueError("Not a regular unlinked artifact")
    return path


def _read_json(path: Path) -> Any:
    with _file(path).open("r", encoding="utf-8-sig") as stream:
        return json.load(stream, object_pairs_hook=_unique_object)


def load_reference(
    path: Path, label: str, slot: str, scope: str, inventory: dict[str, dict[str, str]]
) -> dict[str, Any]:
    """Validate the reference against the independently specified device label and slot."""
    if not _label(label) or slot not in SLOTS or scope not in SCOPES:
        raise ValueError("Specify the expected redacted device label, _a/_b slot, and comparison scope")
    document = _read_json(path)
    if (not isinstance(document, dict)
            or set(document) != {"schema", "evidence_type", "identity_before", "identity_after", "partitions", "super_layout"}
            or type(document["schema"]) is not int or document["schema"] != 1):
        raise ValueError("Reference must have active-slot measurement schema 1")
    if document["evidence_type"] != EVIDENCE_TYPE:
        raise ValueError("Evidence is not an independently collected read-only active-slot measurement")
    expected_identity = {"device_label": label, "slot": slot}
    if document["identity_before"] != expected_identity or document["identity_after"] != expected_identity:
        raise ValueError("Reference identity or slot changed, or differs from the independently expected values")
    partitions = document["partitions"]
    if not isinstance(partitions, dict) or set(partitions) != set(inventory):
        raise ValueError("Reference coverage differs from independent full-system inventory")
    logical_labels = {
        partition_label(name, slot, item) for name, item in inventory.items()
        if item["storage"] == "super_logical"
    }
    geometry = validate_geometry(document["super_layout"], logical_labels, slot)
    allowed = {"label", "logical_size_bytes", "backing_allocated_bytes", *SCOPES}
    for name, record in partitions.items():
        if not isinstance(record, dict) or not set(record) <= allowed:
            raise ValueError(f"{name}: unexpected partition record")
        expected_label = partition_label(name, slot, inventory[name])
        if record.get("label") != expected_label:
            raise ValueError(f"{name}: partition label does not match the declared slot mode")
        logical_size = record.get("logical_size_bytes")
        if type(logical_size) is not int or logical_size <= 0:
            raise ValueError(f"{name}: logical partition length unavailable")
        backing = record.get("backing_allocated_bytes")
        if "backing_allocated_bytes" in record and (type(backing) is not int or backing < 0):
            raise ValueError(f"{name}: invalid backing extent allocation length")
        if expected_label in logical_labels and geometry["logical_partitions"][expected_label]["bytes"] != logical_size:
            raise ValueError(f"{name}: measured logical length disagrees with super descriptor")
        required_scope = "raw_logical" if inventory[name]["role"] == "byte_preserve" else scope
        if required_scope not in record:
            raise ValueError(f"{name}: {required_scope} reference measurement unavailable")
        for selected in SCOPES:
            if selected not in record:
                continue
            try:
                _, size = _identity(record[selected], with_format=selected == "filesystem")
            except ValueError as exc:
                raise ValueError(f"{name}: {selected}: {exc}") from exc
            if selected == "raw_logical" and size != logical_size:
                raise ValueError(f"{name}: raw logical measurement must include the whole logical partition")
            if selected == "raw_payload_prefix" and size > logical_size:
                raise ValueError(f"{name}: measured prefix exceeds logical partition length")
    return document


def verify_active_slot(
    evidence: Path,
    artifacts: Path,
    label: str,
    slot: str,
    scope: str = "raw_logical",
    *,
    coverage: Path,
    layout: Path,
    preserved: Path | None = None,
) -> dict[str, Any]:
    """Compare in-scope artifacts to the trusted receipt without touching a real device."""
    report: dict[str, Any] = {
        "schema_version": 1,
        "status": "rejected",
        "scope": scope,
        "reference_contract_valid": False,
        "comparison_pass": False,
        "raw_logical_byte_match": False,
        "payload_prefix_only_match": False,
        "filesystem_manifest_only_match": False,
        "compared_to_historical_package": False,
        "active_device_reauthenticated": False,
        "fresh_source_build_verified": False,
        "super_layout_verified": False,
        "preserved_partitions_verified": False,
        "byte_preserve_artifacts_match": False,
        "super_logical_geometry_match": False,
        "super_backing_extents_verified": False,
        "runtime_behavior_verified": False,
        "complete_delivery_verified": False,
        "limits": [
            "An offline receipt must be independently trusted; this program does not confirm its origin or freshness.",
            "Backing allocations and bytes after a measured prefix are not compared or deemed padding.",
            "A filesystem-export match does not establish raw image, super layout, install, or runtime equivalence.",
        ],
        "partitions": {},
        "errors": [],
    }
    try:
        inventory = validate_inventory(_read_json(coverage))
        document = load_reference(evidence, label, slot, scope, inventory)
    except (OSError, ValueError, TypeError) as exc:
        report["errors"].append(f"reference_unusable: {exc}")
        return report
    report["reference_contract_valid"] = True
    report["device_label"] = label
    report["active_slot"] = slot
    try:
        labels = set(document["super_layout"]["logical_partitions"])
        candidate_layout = validate_geometry(_read_json(layout), labels, slot)
        report["super_logical_geometry_match"] = candidate_layout == document["super_layout"]
        if not report["super_logical_geometry_match"]:
            report["errors"].append("super_logical_geometry_mismatch")
    except (OSError, ValueError, TypeError) as exc:
        report["errors"].append(f"candidate_super_layout_unusable: {exc}")
    for name, classification in inventory.items():
        record = document["partitions"][name]
        is_preserved = classification["role"] == "byte_preserve"
        selected = "raw_logical" if is_preserved else scope
        expected_hash, expected_size = _identity(record[selected], with_format=selected == "filesystem")
        suffix = ".fs.json" if selected == "filesystem" else ".img"
        directory = preserved if is_preserved else artifacts
        candidate = directory / f"{name}{suffix}" if directory else None
        row: dict[str, Any] = {
            "reference_label": record["label"],
            "logical_size_bytes": record["logical_size_bytes"],
            "artifact": str(candidate) if candidate else None,
            "release_role": classification["role"],
            "measurement_scope": selected,
            "expected_sha256": expected_hash,
            "expected_bytes": expected_size,
            "match": False,
            "errors": [],
        }
        report["partitions"][name] = row
        if "backing_allocated_bytes" in record:
            row["backing_allocated_bytes_not_compared"] = record["backing_allocated_bytes"]
        if selected == "raw_payload_prefix":
            row["unmeasured_logical_tail_bytes"] = record["logical_size_bytes"] - expected_size
        try:
            if candidate is None:
                raise ValueError("Offline byte-preserve input directory not supplied")
            digest, size, stable = _hash_file(_file(candidate))
            row.update(actual_sha256=digest, actual_bytes=size)
            if not stable:
                row["errors"].append("artifact_changed_during_read")
            if size != expected_size:
                row["errors"].append("size_mismatch")
            if digest != expected_hash:
                row["errors"].append("sha256_mismatch")
        except (OSError, ValueError) as exc:
            row["errors"].append(f"artifact_unavailable: {exc}")
        row["match"] = not row["errors"]
    partitions_match = all(report["partitions"][name]["match"] for name in inventory)
    preserve_results = [row["match"] for row in report["partitions"].values()
                        if row["release_role"] == "byte_preserve"]
    report["byte_preserve_artifacts_match"] = bool(preserve_results) and all(preserve_results)
    report["comparison_pass"] = partitions_match and report["super_logical_geometry_match"]
    if partitions_match:
        status, key = {
            "raw_logical": ("active_slot_raw_logical_match", "raw_logical_byte_match"),
            "raw_payload_prefix": ("active_slot_measured_prefix_match_only", "payload_prefix_only_match"),
            "filesystem": ("active_slot_filesystem_manifest_match_only", "filesystem_manifest_only_match"),
        }[scope]
        report[key] = True
        if report["comparison_pass"]:
            report["status"] = status
    else:
        report["errors"].append("one_or_more_active_slot_comparisons_failed")
    return report


def main(argv: list[str] | None = None) -> int:
    """Exit 0 only when selected measurements and super logical geometry all match."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--artifacts-dir", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--candidate-layout", type=Path, required=True)
    parser.add_argument("--preserved-dir", type=Path)
    parser.add_argument("--device-label", required=True)
    parser.add_argument("--slot", choices=SLOTS, required=True)
    parser.add_argument("--scope", choices=SCOPES, default="raw_logical")
    args = parser.parse_args(argv)
    report = verify_active_slot(
        args.reference, args.artifacts_dir, args.device_label, args.slot, args.scope,
        coverage=args.inventory, layout=args.candidate_layout, preserved=args.preserved_dir,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["comparison_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
