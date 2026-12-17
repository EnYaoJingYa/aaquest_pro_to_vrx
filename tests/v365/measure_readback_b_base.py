"""Hash only approved regular B base logical extents of one manual super readback."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any, BinaryIO

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
sys.path.insert(0, str(PROJECT / "tests" / "vendor"))
from partition_scope import inspect_stock_metadata
from verify_active_slot import _read_json
from verify_build_metadata import _regular_path
from verify_images import PARTITIONS, _hash_file
from verify_slot_sizes import DEFAULT_PRODUCT, DEFAULT_RECEIPT, LIVE_TYPE, _slots

READBACK = "vrx_device_firmware_backup/vrx_to_quest_Readback/GeekFlashTool_Readback_20261218033102366/super.img"
EXPECTED_FILE_BYTES = 6442450944
B_METADATA_INDEX = 1
CHUNK_BYTES = 4 * 1024 * 1024
REPARSE_POINT = 0x400


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _fingerprint(item: os.stat_result) -> tuple[int, int, int, int]:
    return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns


def _choose(
    inspected: dict[str, Any], table_sha256: str, lengths: dict[str, int],
) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    """Select independently corroborated B table and disallow ambiguous spans."""
    _require(re.fullmatch(r"[0-9a-f]{64}", table_sha256) is not None, "Invalid approved table digest")
    wanted = {name + "_b" for name in PARTITIONS}
    _require(set(lengths) == wanted, "Size corroboration incomplete")
    layouts = {row["metadata_index"]: row for row in inspected["layouts_by_metadata_index"]}
    first, b = layouts.get(0), layouts.get(B_METADATA_INDEX)
    _require(first is not None and b is not None, "Required corroborating metadata indices missing")
    for mapping in (first, b):
        _require(mapping["primary_backup_identical"] is True, "Metadata primary/backup differ")
        _require(mapping["metadata_tables_sha256"] == table_sha256, "Not the independently reviewed B table")
    _require(first["logical_partitions"] == b["logical_partitions"], "B table mappings inconsistent")
    backing = b["backing_devices"]
    image_bytes, block = inspected["image_bytes"], inspected["block_bytes"]
    _require(len(backing) == 1 and backing[0]["name"] == "super" and backing[0]["bytes"] == image_bytes,
             "Unsupported raw backing device")
    first_data = backing[0]["first_logical_sector"] * 512
    _require(inspected["metadata_reserved_prefix_bytes"] <= first_data < image_bytes,
             "Invalid start of allocatable data")
    selected: dict[str, list[dict[str, Any]]] = {}
    allocated_cow = []
    physical_ranges = []
    for row in b["logical_partitions"]:
        name = row["name"]
        if name.endswith(("-cow", "_cow")) and row["bytes"] > 0:
            allocated_cow.append(name)
        if name not in wanted:
            continue
        _require(name not in selected and row["bytes"] == lengths[name], f"{name}: expected B size mismatch")
        logical = 0
        for extent in row["extents"]:
            length = extent["bytes"]
            _require(type(length) is int and length > 0 and length % block == 0
                     and extent["logical_offset_bytes"] == logical, f"{name}: invalid logical extent")
            if extent["type"] == "linear":
                start = extent["physical_offset_bytes"]
                finish = start + length
                _require(extent["backing_device"] == "super" and
                         first_data <= start < finish <= image_bytes and start % block == 0,
                         f"{name}: invalid linear extent")
                physical_ranges.append((start, finish))
            else:
                _require(extent["type"] == "zero", f"{name}: unsupported extent type")
            logical += length
        _require(logical == lengths[name], f"{name}: logical extents do not cover full base payload")
        selected[name] = row["extents"]
    _require(set(selected) == wanted, "Expected exactly five allowlisted B base partitions")
    end = first_data
    for start, stop in sorted(physical_ranges):
        _require(start >= end, "Overlapping selected physical extents")
        end = stop
    return selected, sorted(allocated_cow)


def _digest_extents(
    stream: BinaryIO, extents: list[dict[str, Any]], chunk_bytes: int = CHUNK_BYTES,
) -> tuple[str, int, int]:
    """Digest geometry order, reading only linear spans; ZERO has no backing read."""
    digest = hashlib.sha256()
    logical = physical = 0
    zeroes = bytes(chunk_bytes)
    for extent in extents:
        left = extent["bytes"]
        is_linear = extent["type"] == "linear"
        _require(is_linear or extent["type"] == "zero", "Unsupported extent type")
        if is_linear:
            stream.seek(extent["physical_offset_bytes"])
        while left:
            amount = min(left, chunk_bytes)
            data = stream.read(amount) if is_linear else zeroes[:amount]
            _require(len(data) == amount, "Short read within the selected regular B base extent")
            digest.update(data)
            physical += amount if is_linear else 0
            logical += amount
            left -= amount
    return digest.hexdigest(), logical, physical


def inspect_regular_b_base(table_sha256: str) -> dict[str, Any]:
    """No partition extraction, writes, device access, or runtime snapshot inference."""
    _require(len(PROJECT.parents) > 2, "Manual reference root is not available in this workspace")
    path = _regular_path(PROJECT.parents[2], READBACK)
    report: dict[str, Any] = {
        "schema": 1,
        "evidence_type": "manual_readback_regular_b_base_logical_hashes_not_merged_runtime",
        "independent_fastbootd_slot": "_b",
        "metadata_index": B_METADATA_INDEX,
        "approved_metadata_tables_sha256": table_sha256,
        "source_bytes": EXPECTED_FILE_BYTES,
        "covers_full_system_scope": False,
        "snapshot_merge_verified": False,
        "current_running_payload_verified": False,
        "partitions": {},
    }
    source = _read_json(DEFAULT_RECEIPT)
    receipt = source["live"]
    _require(receipt["evidence_type"] == LIVE_TYPE and receipt["active_slot"] == "_b", "Missing independent B receipt")
    lengths = _slots(receipt["partition_size_bytes"], "_b")
    before = path.lstat()
    _require(stat.S_ISREG(before.st_mode)
             and not getattr(before, "st_file_attributes", 0) & REPARSE_POINT
             and before.st_size == EXPECTED_FILE_BYTES, "Readback size or type changed")
    with path.open("rb", buffering=0) as stream:
        anchor = _fingerprint(before)
        _require(_fingerprint(os.fstat(stream.fileno())) == anchor, "Readback changed before opening")
        inspected = inspect_stock_metadata(stream, before.st_size)
        selected, cow_names = _choose(inspected, table_sha256, lengths)
        report["metadata_bytes_read"] = inspected["file_bytes_read"]
        report["allocated_cow_names_excluded"] = cow_names
        report["readback_mtime_ns"] = before.st_mtime_ns
        for name in PARTITIONS:
            label = name + "_b"
            digest, logical, physical = _digest_extents(stream, selected[label])
            _require(logical == lengths[label], f"{label}: digest coverage incomplete")
            report["partitions"][label] = {
                "base_sha256": digest,
                "logical_bytes": logical,
                "physical_bytes_read": physical,
                "same_name_cow_present_but_not_read": any(
                    value in cow_names for value in (label + "-cow", label + "_cow")
                ),
                "candidate_status": "no_generated_full_partition_image",
                "candidate_matches_base_bytes": None,
            }
        _require(_fingerprint(os.fstat(stream.fileno())) == anchor, "Readback changed during reading")
    _require(_fingerprint(path.lstat()) == anchor, "Readback path changed during reading")
    for name in PARTITIONS:
        label = name + "_b"
        row = report["partitions"][label]
        candidates = [(f"out/images/{name}.img", "full_image_filename_unverified_origin")]
        if name == "product":
            candidates.append((DEFAULT_PRODUCT, "bounded_product_candidate_not_full_release"))
        for relative, kind in candidates:
            try:
                candidate = _regular_path(PROJECT, relative)
            except FileNotFoundError:
                continue
            digest, length, stable = _hash_file(candidate)
            _require(stable, f"{label}: candidate changed during reading")
            match = digest == row["base_sha256"] and length == row["logical_bytes"]
            row.update(candidate_status=kind, candidate_sha256=digest, candidate_bytes=length,
                       candidate_matches_base_bytes=match)
            break
    report["base_hashes_complete_for_five_only"] = True
    return report


def main(argv: list[str] | None = None) -> int:
    """Exit 0 means the five base digests were measured, not acceptance."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviewed-b-table-sha256", required=True, help="Independently checked B table fingerprint")
    args = parser.parse_args(argv)
    try:
        result = inspect_regular_b_base(args.reviewed_b_table_sha256)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"status": "measurement_rejected", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
