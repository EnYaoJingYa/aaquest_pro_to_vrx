"""Compare one freshly rebuilt VENDOR_B candidate with the locked 2026-12-18 readback.

The manual readback is opened only inside the reviewed vendor_b extent and is
never passed to a build recipe.  Both full extent SHA-256 and direct bytes are
checked; no readback bytes are copied or materialized.
"""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import sys
from typing import BinaryIO

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/vendor"), str(ROOT / "toolchain/local/python-ext4")]

from partition_scope import inspect_stock_metadata
from vendor_recovery_delta import (
    BoundedReader,
    LENGTH,
    STOCK_SHA,
    TABLE_SHA,
    TARGET_SHA,
    digest_stream,
    fingerprint,
)

READBACK = (
    ROOT.parents[2]
    / "vrx_device_firmware_backup/vrx_to_quest_Readback/"
    "GeekFlashTool_Readback_20261218033102366/super.img"
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def count_differing_bytes(left: BinaryIO, right: BinaryIO, total: int) -> int:
    """Count exact byte differences over a fixed equal-sized range."""
    require(total >= 0, "Negative comparison length")
    remaining = total
    differences = 0
    while remaining:
        width = min(4 * 1024 * 1024, remaining)
        a = left.read(width)
        b = right.read(width)
        require(len(a) == width and len(b) == width, "Truncated comparison stream")
        if a != b:
            differences += sum(x != y for x, y in zip(a, b))
        remaining -= width
    return differences


def compare(candidate_path: Path) -> dict:
    candidate = candidate_path.resolve()
    allowed = (ROOT / "out/vendor_b").resolve()
    require(allowed in candidate.parents, "Candidate must be below out/vendor_b")
    require(candidate.is_file(), "Candidate image is missing")
    require(candidate.stat().st_size == LENGTH, "Candidate length differs")
    require(READBACK.is_file(), "Locked 2026-12-18 readback is missing")
    before = [fingerprint(candidate), fingerprint(READBACK)]
    require(before[0][2] == LENGTH, "Candidate length differs before open")
    require(before[1][2] == 6442450944, "Readback super length differs")

    with candidate.open("rb") as candidate_stream, READBACK.open("rb") as readback_stream:
        candidate_sha = digest_stream(candidate_stream)
        require(candidate_sha == TARGET_SHA, "Candidate SHA-256 is not the reviewed VENDOR_B base")
        metadata = inspect_stock_metadata(readback_stream, 6442450944)
        layouts = {row["metadata_index"]: row for row in metadata["layouts_by_metadata_index"]}
        for index in (0, 1):
            require(
                layouts[index]["primary_backup_identical"]
                and layouts[index]["metadata_tables_sha256"] == TABLE_SHA,
                "Unreviewed manual readback layout table",
            )
        rows = [
            row
            for row in layouts[1]["logical_partitions"]
            if row["name"] == "vendor_b"
        ]
        require(
            len(rows) == 1
            and rows[0]["bytes"] == LENGTH
            and len(rows[0]["extents"]) == 1,
            "Unreviewed vendor_b extent count",
        )
        extent = rows[0]["extents"][0]
        require(
            extent
            == {
                "logical_offset_bytes": 0,
                "bytes": LENGTH,
                "type": "linear",
                "backing_device": "super",
                "physical_offset_bytes": 3519021056,
            },
            "Changed vendor_b extent",
        )
        bounded = io.BufferedReader(
            BoundedReader(readback_stream, extent["physical_offset_bytes"], LENGTH)
        )
        readback_sha = digest_stream(bounded)
        require(readback_sha == TARGET_SHA, "Readback vendor_b range SHA-256 differs")
        candidate_stream.seek(0)
        bounded.seek(0)
        differences = count_differing_bytes(candidate_stream, bounded, LENGTH)
        require(differences == 0, f"Candidate and readback vendor_b differ in {differences} bytes")

    after = [fingerprint(candidate), fingerprint(READBACK)]
    require(before == after, "Candidate or readback changed during comparison")
    return {
        "schema": 1,
        "status": "exact_byte_equal_to_20261218_vendor_b_base",
        "candidate": str(candidate.relative_to(ROOT)),
        "candidate_bytes": LENGTH,
        "candidate_sha256": candidate_sha,
        "readback_super": str(READBACK),
        "readback_physical_offset": extent["physical_offset_bytes"],
        "readback_bytes": LENGTH,
        "readback_range_sha256": readback_sha,
        "differing_bytes": differences,
        "full_extent_byte_equal": True,
        "stock_sha256_not_rebuilt_target": STOCK_SHA,
        "readback_used_as_build_input": False,
        "readback_written": False,
        "device_accessed": False,
        "runtime_validated": False,
        "scope": "Only the locked 2026-12-18 vendor_b base extent; not COW/runtime or a flash package",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(compare(args.candidate), indent=2, ensure_ascii=False))
        return 0
    except (OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
