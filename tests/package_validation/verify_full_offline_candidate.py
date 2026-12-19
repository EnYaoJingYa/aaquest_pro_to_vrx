"""Compare an offline ROM build with reviewed readback receipts; never build or flash."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
from typing import Any, BinaryIO

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tests" / "vendor"))
from check_vendor_partition_scope import inspect_stock_metadata
sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_readback_b_base import _digest_extents, _fingerprint
from check_super_slot_coverage import compare_ranges
from verify_active_slot import _read_json
from verify_build_metadata import _identity, _regular_path

PRODUCTION_LOGICAL = {
    index: {f"{n}_{slot}" for n in ("system", "system_ext", "product", "vendor", "odm")}
    for index, slot in ((1, "b"), (2, "a"))
}
PRODUCTION_PHYSICAL = {
    f"{n}_{slot}" for n in (
        "boot", "recovery", "dtbo", "dsp", "bluetooth", "aop", "qupfw", "modem", "vm-linux", "vm-system"
    ) for slot in ("a", "b")
}
METADATA_ONLY = ("vbmeta_a", "vbmeta_b", "vbmeta_system_a", "vbmeta_system_b")
PINNED = {
    "geometry": ("tests/vendor/v365_manual_readback_geometry_receipt.json",
                 "31cce1fd634e0656c35dd9bab1e941fff44282ada8492f060e99d56c8cbeb9bc"),
    "b": ("tests/package_validation/readback_b_base_receipt.json",
          "f3c801bcf8b3b44b86fe2ee4521ebf95deb401a5963a9096e2676a746c324b00"),
    "physical": ("tests/stock_partitions/direct_preservation_receipt.json",
                 "f45b11f159c88d959bc44d178739553cd45f040613fbe2b2296ed222d8fe12c2"),
    "additional": ("tests/stock_partitions/additional_stock_firmware_receipt.json",
                   "7c428e8597b14aaa83ef0907928f44623fbda169918134a809c9c068fdca0ca7"),
}
MAX_RECEIPT_BYTES = 128 * 1024
READ_CHUNK = 4 * 1024 * 1024
REPARSE_POINT = 0x400


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _pinned(key: str) -> dict[str, Any]:
    relative, digest = PINNED[key]
    file = _regular_path(ROOT, relative)
    with file.open("rb") as stream:
        raw = stream.read(MAX_RECEIPT_BYTES + 1)
    _need(len(raw) <= MAX_RECEIPT_BYTES, f"{key}: reference receipt too large")
    _need(hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest() == digest,
          f"{key}: reviewed reference receipt changed")
    decoded = _read_json(file)
    _need(json.loads(raw.decode("utf-8")) == decoded, f"{key}: reference changed while read")
    return decoded


def _pair_table(payload: dict[str, Any]) -> dict[int, tuple[str, str]]:
    return {
        row["metadata_index"]: (row["metadata_header_sha256"], row["metadata_tables_sha256"])
        for row in payload["layouts_by_metadata_index"]
    }


def _hash_receipt(digest: str, size: int) -> tuple[str, int]:
    return _identity({"sha256": digest, "bytes": size})


def _known_references() -> dict[str, Any]:
    geometry, b, preserved, extra = [_pinned(key) for key in ("geometry", "b", "physical", "additional")]
    _need(geometry["evidence_type"] == "user_supplied_manual_readback_metadata_geometry_receipt",
          "Not the manual-readback geometry")
    _need(b["evidence_type"] == "manual_readback_regular_b_base_logical_hashes_not_merged_runtime",
          "Not the regular B base digest receipt")
    _need(preserved["source_metadata_stable"] is True and
          preserved["geometry_receipt_normalized_sha256"] == PINNED["geometry"][1],
          "Physical digest provenance not anchored to the geometry receipt")
    s = geometry["super"]
    _need(s["header_and_table_sha256_verified"] is True and
          all(x["primary_backup_identical"] is True for x in s["captured_index_entries"]),
          "Unverified primary/backup metadata")
    geometry_tuple = (s["image_bytes"], s["metadata_slots"], s["logical_block_bytes"],
                      s["metadata_copy_max_bytes"], s["metadata_reserved_prefix_bytes"])
    pairs = {row["metadata_index"]: (row["header_sha256_full_bytes"], row["tables_sha256"])
             for row in s["captured_index_entries"]}
    _need(set(pairs) == {0, 1, 2} and pairs[1][1] == b["approved_metadata_tables_sha256"],
          "Reference readback B hash table is not anchored to metadata")
    _need(set(b["partitions"]) == PRODUCTION_LOGICAL[1], "Incomplete reviewed B base roster")
    logical = {n: _hash_receipt(row["base_sha256"], row["logical_bytes"])
               for n, row in b["partitions"].items()}

    physical = {}
    for row in preserved["partitions"]:
        _need(row["identical"] is True and row["stock_sha256"] == row["manual_sha256"],
              "Physical receipt is not stock-identical")
        _need(row["label"] in PRODUCTION_PHYSICAL and row["label"] not in physical,
              "Unexpected or duplicate preserved label")
        physical[row["label"]] = _hash_receipt(row["manual_sha256"], row["bytes_each"])
    for row in extra["partitions"]:
        label = row["partition"]
        _need(label in PRODUCTION_PHYSICAL and label not in physical and
              row["sha256"] == row["readback_sha256"], "Unexpected or nonidentical extra partition")
        physical[label] = _hash_receipt(row["readback_sha256"], row["bytes"])
    return {
        "geometry": geometry_tuple,
        "tables": pairs,
        "logical": logical,
        "physical": physical,
    }


def compare_super(
    stream: BinaryIO,
    image_bytes: int,
    reference: dict[str, Any],
    logical_by_index: dict[int, set[str]],
    *,
    a_index: int,
    b_index: int,
) -> dict[str, Any]:
    """Validate actual raw metadata and measure only attributed regular extents."""
    info = inspect_stock_metadata(stream, image_bytes)
    geometry = (
        info["image_bytes"], info["metadata_slots"], info["block_bytes"],
        info["metadata_copy_max_bytes"], info["metadata_reserved_prefix_bytes"],
    )
    if reference["geometry"] != geometry or reference["tables"] != _pair_table(info):
        return {"status": "candidate_super_metadata_differs", "payload_bytes_read": 0,
                "logical": {}, "whole_super_exact": False}
    layouts = {x["metadata_index"]: x for x in info["layouts_by_metadata_index"]}
    lower = layouts[b_index]["backing_devices"][0]["first_logical_sector"] * 512
    a_overlap = compare_ranges(
        layouts[a_index], layouts[b_index], lower, image_bytes, info["block_bytes"],
        a_labels=logical_by_index[a_index], b_labels=logical_by_index[b_index],
    )
    compared = {}
    physical_read = 0
    reviewed = reference["logical"]
    cow = {
        row["name"] for layout in layouts.values() for row in layout["logical_partitions"]
        if row["name"].endswith(("-cow", "_cow")) and row["bytes"] > 0
    }
    for index, labels in sorted(logical_by_index.items()):
        layout = layouts[index]
        rows = {r["name"]: r for r in layout["logical_partitions"]}
        _need(labels <= set(rows), f"Required rows not found in index {index}")
        for label in sorted(labels):
            row = rows[label]
            reason = None
            if index == a_index and a_overlap[label]["physical_bytes_aliased_across_tables"]:
                reason = "a_aliases_b_mapping_not_independent"
            elif label not in reviewed:
                reason = "no_independently_reviewed_payload_digest"
            if reason:
                compared[label] = {"status": reason, "logical_bytes": row["bytes"], "digest": None}
                continue
            digest, logical_bytes, amount = _digest_extents(stream, row["extents"])
            physical_read += amount
            compared[label] = {
                "status": "equal_digest_and_length" if (digest, logical_bytes) == reviewed[label]
                else "different_digest_or_length",
                "logical_bytes": logical_bytes,
                "digest": digest,
            }

    measured = [row for row in compared.values() if row["digest"] is not None]
    measured_match = bool(measured) and all(
        row["status"] == "equal_digest_and_length" for row in measured
    )
    logical_matched = bool(compared) and all(
        row["status"] == "equal_digest_and_length" for row in compared.values()
    )
    # Aliasing describes the captured mapping, not an omitted physical image.
    a_aliased = sum(row["physical_bytes_aliased_across_tables"] for row in a_overlap.values())
    a_evidence = (
        "physical_alias_in_capture" if a_aliased
        else "independent_payloads_match" if all(
            compared[label]["status"] == "equal_digest_and_length"
            for label in logical_by_index[a_index]
        )
        else "independent_payloads_not_proven"
    )
    # Whole physical equality would require data outside the scope of these
    # receipts, so neither slot metadata nor approved extent hashes claim it.
    return {
        "status": "regular_logical_matches_only" if logical_matched else "regular_logical_incomplete_or_different",
        "metadata_pairs_match": True,
        "all_required_regular_logical_match": logical_matched,
        "a_aliased_bytes": a_aliased,
        "independent_a_diagnostic": a_evidence,
        "reviewed_regular_base_payloads_match": measured_match,
        "reviewed_regular_base_payloads_count": len(measured),
        "allocated_cow_not_read": sorted(cow),
        "payload_bytes_read": physical_read,
        "logical": compared,
        "whole_super_exact": False,
    }


def _open_candidate(relative: str) -> tuple[BinaryIO, Path, os.stat_result]:
    file = _regular_path(ROOT, relative)
    before = file.lstat()
    _need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
          and not getattr(before, "st_file_attributes", 0) & REPARSE_POINT,
          "Candidate must be an ordinary distinct file, not a link")
    stream = file.open("rb", buffering=0)
    try:
        _need(_fingerprint(os.fstat(stream.fileno())) == _fingerprint(before),
              "Candidate changed before opening")
    except ValueError:
        stream.close()
        raise
    return stream, file, before


def _stable_candidate(stream: BinaryIO, file: Path, before: os.stat_result) -> None:
    _need(_fingerprint(os.fstat(stream.fileno())) == _fingerprint(before)
          and _fingerprint(file.lstat()) == _fingerprint(before), "Candidate changed during verification")


def _compare_standalone(candidate: str, label: str, expected: tuple[str, int] | None) -> str:
    if expected is None:
        return "no_independently_reviewed_payload_digest"
    relative = f"{candidate}/{label}.img"
    try:
        stream, file, before = _open_candidate(relative)
    except FileNotFoundError:
        return "candidate_missing"
    with stream:
        if before.st_size != expected[1]:
            return "different_length"
        digest = hashlib.sha256()
        while chunk := stream.read(READ_CHUNK):
            digest.update(chunk)
        _stable_candidate(stream, file, before)
    return "equal_digest_and_length" if digest.hexdigest() == expected[0] else "different_digest"


def inspect_candidate(candidate_folder: str | None, *, physical_stage: bool = False) -> dict[str, Any]:
    """Report only verified facts; never make an offline or hardware release claim."""
    ref = _known_references()
    report = {
        "schema": 1,
        "reference_is_comparison_only": True,
        "primary_acceptance": "captured_physical_backup_equality",
        # Scoped receipts are not proof of equality of the entire backup.
        "captured_physical_backup_verified": False,
        "reference_physical_proofs_available": len(ref["physical"]),
        "reference_proves_independent_a": False,
        "metadata_only_partitions_not_byte_verified": METADATA_ONLY,
        "excluded": ("userdata", "device_ids", "keys", "unit_calibration", "unallocated_storage"),
        "candidate": "not_supplied",
        "full_scope_match": False,
        "build_provenance_verified": False,
        "hardware_pass": False,
        "release_ready": False,
    }
    if candidate_folder is None:
        return report
    _need(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", candidate_folder) is not None,
          "Candidate must be one ordinary folder directly below out/")
    candidate = f"out/{candidate_folder}"
    report["candidate"] = candidate
    physical_root = candidate if physical_stage else f"{candidate}/images"
    report["physical"] = {label: _compare_standalone(physical_root, label, ref["physical"].get(label))
                          for label in sorted(PRODUCTION_PHYSICAL)}
    if physical_stage:
        report["super"] = {"status": "not_a_super_build", "whole_super_exact": False}
        return report
    try:
        stream, file, before = _open_candidate(f"{candidate}/images/super.img")
    except FileNotFoundError:
        report["super"] = {"status": "candidate_missing", "whole_super_exact": False}
        return report
    with stream:
        if before.st_size != ref["geometry"][0]:
            report["super"] = {"status": "different_raw_length", "whole_super_exact": False}
            return report
        report["super"] = compare_super(stream, before.st_size, ref, PRODUCTION_LOGICAL, a_index=2, b_index=1)
        _stable_candidate(stream, file, before)
    return report


def main() -> int:
    """Print a JSON receipt and return nonzero unless full scoped equality is proven."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--candidate", help="One fresh out/<folder> containing images/super.img and known images")
    mode.add_argument("--physical-stage", help="One fresh stock-only output folder directly below out/")
    args = parser.parse_args()
    try:
        report = inspect_candidate(args.candidate or args.physical_stage, physical_stage=args.physical_stage is not None)
    except (OSError, ValueError, TypeError, KeyError, struct.error, UnicodeError) as error:
        print(json.dumps({"status": "verification_error", "error": str(error),
                          "full_scope_match": False, "hardware_pass": False, "release_ready": False}))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["full_scope_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
