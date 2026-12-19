"""Offline size-only check for scoped active-slot fastbootd measurements."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_active_slot import _read_json
from verify_build_metadata import _regular_path, _relative
from verify_package_images import PARTITIONS

HERE = Path(__file__).resolve().parent
DEFAULT_ROOT = HERE.parents[1]
DEFAULT_RECEIPT = HERE / "scoped_size_receipt_b.json"
LIVE_TYPE = "current_vrx_fastbootd_partition_size_handoff"
STOCK_TYPE = "stock_reference_super_metadata_only"
DEFAULT_PRODUCT = "out/product/no_reference_harness/project/out/product/build001/product.candidate.img"


def _slots(values: Any, slot: str) -> dict[str, int]:
    keys = {name + slot for name in PARTITIONS}
    if not isinstance(values, dict) or set(values) != keys:
        raise ValueError("Exactly the five scoped partition labels for the declared slot are required")
    if any(type(size) is not int or not 0 < size <= 2**63 - 1 for size in values.values()):
        raise ValueError("A partition size is not a positive exact integer byte count")
    return values


def check_sizes(root: Path, receipt_path: Path, candidates: dict[str, str]) -> dict[str, Any]:
    """Compare stat lengths only; never inspect an image's content."""
    report: dict[str, Any] = {
        "schema": 1,
        "status": "rejected",
        "receipt_valid": False,
        "scoped_candidate_sizes_all_match": False,
        "active_device_read_by_tool": False,
        "full_system_scope_verified": False,
        "sha256_checked": False,
        "raw_image_equivalence_verified": False,
        "current_super_geometry_verified": False,
        "release_verified": False,
        "partitions": {},
        "errors": [],
    }
    try:
        doc = _read_json(receipt_path)
        if (not isinstance(doc, dict) or set(doc) != {"schema", "scope", "live", "stock"}
                or type(doc["schema"]) is not int or doc["schema"] != 1
                or doc["scope"] != "five_observed_logical_partition_sizes_only"):
            raise ValueError("Expected scoped size-only receipt schema 1")
        live, stock = doc["live"], doc["stock"]
        if (not isinstance(live, dict) or set(live) != {"evidence_type", "active_slot", "partition_size_bytes"}
                or live["evidence_type"] != LIVE_TYPE or live["active_slot"] not in ("_a", "_b")):
            raise ValueError("Not a reported current fastbootd scoped observation")
        slot = live["active_slot"]
        if (not isinstance(stock, dict)
                or set(stock) != {"evidence_type", "build", "metadata_index", "slot_suffix", "partition_size_bytes"}
                or stock["evidence_type"] != STOCK_TYPE or stock["build"] != "1154"
                or type(stock["metadata_index"]) is not int
                or stock["metadata_index"] != {"_a": 0, "_b": 1}[slot] or stock["slot_suffix"] != slot):
            raise ValueError("Original layout reference must be the corresponding VRX 1154 stock metadata index")
        live_sizes, stock_sizes = _slots(live["partition_size_bytes"], slot), _slots(stock["partition_size_bytes"], slot)
        if not set(candidates) <= set(PARTITIONS):
            raise ValueError("Candidate name is not within this five-partition receipt")
    except (OSError, ValueError, TypeError) as exc:
        report["errors"].append(f"size_receipt_unusable: {exc}")
        return report

    report.update(receipt_valid=True, reported_active_slot=slot, stock_metadata_index=stock["metadata_index"])
    for name in PARTITIONS:
        label = name + slot
        live_size, stock_size = live_sizes[label], stock_sizes[label]
        path = candidates.get(name, f"out/images/{name}.img")
        row: dict[str, Any] = {
            "current_reported_bytes": live_size,
            "stock_metadata_bytes": stock_size,
            "current_minus_stock_bytes": live_size - stock_size,
            "candidate_path": path,
            "candidate_size_matches_current": None,
        }
        report["partitions"][label] = row
        try:
            canonical = _relative(path)
            if not canonical.startswith("out/") or Path(canonical).name not in {name + ".img", name + ".candidate.img"}:
                raise ValueError("Expected the project out/ directory and the matching image filename")
            # Only filesystem metadata is consulted; no file descriptor is used for image data.
            size = _regular_path(root.resolve(), canonical).stat().st_size
            row["candidate_bytes"] = size
            row["candidate_size_matches_current"] = size == live_size
            row["status"] = "size_match_only" if size == live_size else "size_mismatch"
        except (OSError, ValueError, TypeError) as exc:
            row["status"] = "candidate_unavailable"
            row["reason"] = str(exc)

    rows = report["partitions"].values()
    report["current_scoped_total_bytes"] = sum(live_sizes.values())
    report["stock_scoped_total_bytes"] = sum(stock_sizes.values())
    report["candidate_lengths_checked"] = sum(row["candidate_size_matches_current"] is not None for row in rows)
    report["candidate_lengths_matching"] = sum(row["candidate_size_matches_current"] is True for row in rows)
    report["scoped_candidate_sizes_all_match"] = report["candidate_lengths_matching"] == len(PARTITIONS)
    report["status"] = (
        "all_five_scoped_candidate_sizes_match_only" if report["scoped_candidate_sizes_all_match"]
        else "scoped_size_check_incomplete_or_mismatch"
    )
    if not report["scoped_candidate_sizes_all_match"]:
        report["errors"].append("one_or_more_candidate_sizes_missing_or_different")
    return report


def main(argv: list[str] | None = None) -> int:
    """Return 0 only if all five scoped candidate lengths match; never accept a ROM."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, default=DEFAULT_RECEIPT)
    parser.add_argument("--candidate", action="append", default=[], metavar="PARTITION=PROJECT_OUT_PATH")
    args = parser.parse_args(argv)
    overrides: dict[str, str] = {}
    for argument in args.candidate:
        name, marker, path = argument.partition("=")
        if not marker or not path or name not in PARTITIONS or name in overrides:
            parser.error("--candidate requires one unique partition=project_relative_out_path")
        overrides[name] = path
    if "product" not in overrides and not (DEFAULT_ROOT / "out/images/product.img").exists():
        overrides["product"] = DEFAULT_PRODUCT
    result = check_sizes(DEFAULT_ROOT, args.receipt, overrides)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["scoped_candidate_sizes_all_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
