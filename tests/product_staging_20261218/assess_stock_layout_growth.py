"""Calculate a non-destructive allocation lower bound for explicitly sized built B images."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
from typing import Any

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from stage_product_fixture import (PROJECT, STOCK_SUPER, STOCK_SIZE, STOCK_B_TABLE_SHA,
                                   anchor, inspect_stock_metadata, pinned_build, require,
                                   _regular_path)

EXPECTED = ("system_b", "system_ext_b", "product_b", "vendor_b", "odm_b")


def parse_lengths(rows: list[str], block: int) -> dict[str, int]:
    """Require canonical named lengths; never import target/readback files."""
    result = {}
    for row in rows:
        match = re.fullmatch(r"([a-z_]+)=([1-9][0-9]{0,14})", row)
        require(match is not None, "Use --image PARTITION=POSITIVE_BYTES")
        name, size = match[1], int(match[2])
        require(name in EXPECTED and name not in result, f"Unknown or repeated partition {name}")
        require(size % block == 0, f"Unaligned generated length: {name}")
        result[name] = size
    require(bool(result), "At least one independently generated image length is required")
    return result


def capacity(meta: dict[str, Any], table: dict[str, Any], lengths: dict[str, int]) -> dict[str, Any]:
    """A conservative lower bound: no existing allocation or COW is moved or reclaimed."""
    by_name = {p["name"]: p for p in table["logical_partitions"]}
    groups = {g["name"]: g for g in table["groups"]}
    backing = table["backing_devices"][0]
    block = meta["block_bytes"]
    first = backing["first_logical_sector"] * 512
    end = meta["image_bytes"]
    all_ranges = sorted((e["physical_offset_bytes"], e["physical_offset_bytes"] + e["bytes"], p["name"])
                        for p in by_name.values() for e in p["extents"] if e["type"] == "linear")
    require(first % block == end % block == 0 and 0 <= first < end, "Invalid physical bounds")
    cursor = first
    free_bytes = 0
    free_ranges = 0
    for start, stop, _ in all_ranges:
        require(cursor <= start < stop <= end and start % block == stop % block == 0,
                "Invalid or overlapping stock physical extents")
        free_bytes += start - cursor
        free_ranges += start > cursor
        cursor = stop
    free_bytes += end - cursor
    free_ranges += end > cursor
    require(set(lengths) <= set(EXPECTED) and bool(lengths), "Invalid partition length set")
    entries = {}
    group_growth = {}
    for name, requested in sorted(lengths.items()):
        baseline = by_name[name]
        require(type(requested) is int and requested > 0 and requested % block == 0,
                f"Invalid generated length: {name}")
        current = baseline["bytes"]
        require(current == sum(e["bytes"] for e in baseline["extents"] if e["type"] == "linear"),
                f"Selected stock partition has unsupported non-linear coverage: {name}")
        extra = max(0, requested - current)
        entries[name] = {"stock_logical_bytes": current, "explicit_generated_bytes": requested,
                         "minimum_append_bytes": extra, "shrink_bytes_not_reclaimed": max(0, current - requested),
                         "group": baseline["group"]}
        group_growth[baseline["group"]] = group_growth.get(baseline["group"], 0) + extra
    by_group = {}
    for name, growth in sorted(group_growth.items()):
        group = groups[name]
        remaining = group["maximum_bytes"] - group["used_bytes"] if group["maximum_bytes"] else None
        require(remaining is None or remaining >= 0, "Stock group already over bounds")
        by_group[name] = {"remaining_group_bytes": remaining, "append_bytes": growth,
                          "minimum_extra_group_quota_bytes": max(0, growth - remaining) if remaining is not None else 0}
    known_growth = sum(row["minimum_append_bytes"] for row in entries.values())
    shortage = max(0, known_growth - free_bytes)
    missing = [name for name in EXPECTED if name not in lengths]
    complete = not missing
    blockers = []
    if shortage:
        blockers.append("additional_physical_bytes_required")
    if any(g["minimum_extra_group_quota_bytes"] for g in by_group.values()):
        blockers.append("additional_group_quota_required")
    return {"scope": "pinned original VRX slot B; arithmetic only; no extent or release plan",
            "required_lengths_complete_for_slot_b": complete,
            "missing_generated_lengths": missing, "metadata_tables_sha256": table["metadata_tables_sha256"],
            "original_physical_unallocated_bytes": free_bytes, "original_physical_unallocated_ranges": free_ranges,
            "physical_bytes_pinned_including_cow": end - first - free_bytes,
            "cow_physical_bytes_pinned": sum(b - a for a, b, n in all_ranges if n.endswith("-cow")),
            "minimum_append_bytes_from_known_generated_images": known_growth,
            "minimum_extra_backing_bytes_from_known_generated_images": shortage,
            "minimum_extra_backing_bytes_for_complete_input_set": shortage if complete else None,
            "groups": by_group, "logical_images": entries, "known_blockers": blockers,
            "repack_attempted": False, "flashable": False, "full_rom": False,
            "old_or_manual_reference_inputs": False, "device_access": False}


def stock_metadata() -> tuple[dict[str, Any], dict[str, Any]]:
    """Read checksummed metadata, never inspect logical partitions or their payloads."""
    path = _regular_path(PROJECT.parents[2], STOCK_SUPER)
    before = anchor(path.lstat())
    require(before[2] == STOCK_SIZE, "Stock container size changed")
    with path.open("rb") as stream:
        require(anchor(os.fstat(stream.fileno())) == before, "Stock container changed before open")
        meta = inspect_stock_metadata(stream, before[2])
        require(anchor(os.fstat(stream.fileno())) == before, "Stock container changed while reading")
    require(anchor(path.lstat()) == before, "Stock container path changed")
    table = meta["layouts_by_metadata_index"][1]
    require(table["metadata_index"] == 1 and table["metadata_tables_sha256"] == STOCK_B_TABLE_SHA,
            "Original B table fingerprint mismatch")
    return meta, table


def verify_product_origin(run: str, expected: int) -> dict[str, str]:
    """Corroborate the explicitly supplied product length against the independent build."""
    image, expected_sha, receipt_sha = pinned_build(run)
    initial = anchor(image.lstat())
    require(initial[2] == expected, "Caller length differs from generated PRODUCT")
    digest = hashlib.sha256()
    with image.open("rb") as stream:
        require(anchor(os.fstat(stream.fileno())) == initial, "Generated candidate changed before open")
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        require(anchor(os.fstat(stream.fileno())) == initial, "Generated candidate changed while reading")
    require(anchor(image.lstat()) == initial and digest.hexdigest() == expected_sha, "Generated PRODUCT digest mismatch")
    return {"source": "fresh_stock_only_build_receipt_and_generated_file", "build_receipt_sha256": receipt_sha,
            "image_sha256": expected_sha}


def report_status(result: dict[str, Any]) -> int:
    """Do not confuse incomplete inputs or bounds with release success."""
    if result["known_blockers"]:
        return 1
    return 0 if result["required_lengths_complete_for_slot_b"] else 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", action="append", default=[], metavar="PARTITION=BYTES")
    parser.add_argument("--product-build-run", help="Corroborate explicit product_b length with this local build")
    args = parser.parse_args(argv)
    try:
        meta, table = stock_metadata()
        lengths = parse_lengths(args.image, meta["block_bytes"])
        report = capacity(meta, table, lengths)
        report["stock_metadata_bytes_read"] = meta["file_bytes_read"]
        report["length_sources"] = {n: {"source": "caller_explicit_not_verified"} for n in lengths}
        if args.product_build_run:
            require("product_b" in lengths, "--product-build-run requires --image product_b=BYTES")
            report["length_sources"]["product_b"] = verify_product_origin(args.product_build_run, lengths["product_b"])
    except (ValueError, OSError, KeyError, IndexError, TypeError, struct.error) as exc:
        print(json.dumps({"status": "capacity_check_rejected", "error": str(exc)}))
        return 2
    print(json.dumps(report, indent=2))
    return report_status(report)


if __name__ == "__main__":
    raise SystemExit(main())
