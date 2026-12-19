"""Independently verify original-only multimedia build artifacts against VENDOR_B."""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import stat
import sys
import tarfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_vendor_multimedia import (
    ARCHIVE_SHA, PATHS, ROOT, STOCK, checked_local_file, describe,
)
from ext4 import Volume
from check_vendor_partition_scope import inspect_stock_metadata
from audit_vendor_delta import (
    BoundedReader, LENGTH, STOCK_SHA, TABLE_SHA, TARGET_SHA,
    digest_stream, fingerprint, require,
)

READBACK = ROOT / (
    "reference/local/acceptance/"
    "20261218/super.img"
)


def check_archive(path: Path) -> str:
    """Verify archive shape and exact content commitment before parsing."""
    require(path.stat().st_size == 399360, "Unexpected media archive size")
    with path.open("rb") as stream:
        digest = digest_stream(stream)
    require(digest == ARCHIVE_SHA, "Archive does not match the stock-only build commitment")
    return digest


def main() -> int:
    """Verify independently built assets and selected inode metadata only."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--repeat", type=Path, required=True)
    args = parser.parse_args()
    first = checked_local_file(args.candidate)
    second = checked_local_file(args.repeat)
    require(first.parent != second.parent and not first.samefile(second), "Provide two distinct build outputs")
    stock_path = checked_local_file(STOCK)
    readback_path = checked_local_file(READBACK)
    files = (first, second, stock_path, readback_path)
    before = [fingerprint(path) for path in files]
    require(before[2][2] == LENGTH and before[3][2] == 6442450944, "Wrong source size")
    require(check_archive(first) == check_archive(second), "Build hashes disagree")
    with stock_path.open("rb") as stock, readback_path.open("rb") as reference, tarfile.open(first, "r:") as archive:
        require(digest_stream(stock) == STOCK_SHA, "Incorrect original VRX 1154 VENDOR")
        stock.seek(0)
        original = Volume(stock)
        metadata = inspect_stock_metadata(reference, before[3][2])
        layouts = {row["metadata_index"]: row for row in metadata["layouts_by_metadata_index"]}
        for index in (0, 1):
            require(
                layouts[index]["primary_backup_identical"] and
                layouts[index]["metadata_tables_sha256"] == TABLE_SHA,
                "Unrecognized manual-readback table",
            )
        vendors = [row for row in layouts[1]["logical_partitions"] if row["name"] == "vendor_b"]
        reviewed_extent = {
            "logical_offset_bytes": 0, "bytes": LENGTH, "type": "linear",
            "backing_device": "super", "physical_offset_bytes": 3519021056,
        }
        require(
            len(vendors) == 1 and vendors[0]["bytes"] == LENGTH and
            vendors[0]["extents"] == [reviewed_extent],
            "Unexpected VENDOR_B physical extent",
        )
        bounded = io.BufferedReader(BoundedReader(reference, 3519021056, LENGTH))
        require(digest_stream(bounded) == TARGET_SHA, "Unrecognized VENDOR_B contents")
        bounded.seek(0)
        current = Volume(bounded)
        require(archive.getnames() == list(PATHS), "Unexpected archive members")
        results = {}
        for name in PATHS:
            member = archive.getmember(name)
            old_inode, old_metadata = describe(original, name)
            new_inode, new_metadata = describe(current, name)
            require(
                member.isfile() and member.size == old_metadata["i_size"] and
                member.uid == old_metadata["i_uid"] and member.gid == old_metadata["i_gid"] and
                member.mode == stat.S_IMODE(old_metadata["mode"]) and member.mtime == old_metadata["i_mtime"],
                f"Archive metadata not derived from original {name}",
            )
            generated = archive.extractfile(member)
            require(generated is not None, f"Missing archive member: {name}")
            with generated:
                generated_hash = digest_stream(generated)
            require(generated_hash == digest_stream(old_inode.open()), f"Archive asset is not original: {name}")
            results[name] = {
                "same_content_sha": generated_hash == digest_stream(new_inode.open()),
                "metadata_difference_fields": sorted(
                    key for key in old_metadata if old_metadata[key] != new_metadata[key]
                ),
            }
    require(before == [fingerprint(path) for path in files], "Input changed during verification")
    exact = sum(row["same_content_sha"] and not row["metadata_difference_fields"] for row in results.values())
    report = {
        "status": "allowlisted_stock_assets_match" if exact == len(PATHS) else "mismatch",
        "exact": exact,
        "total": len(PATHS),
        "archive_sha256": ARCHIVE_SHA,
        "excluded": ["device access", "policy changes", "extended attributes", "per-unit calibration"],
        "full_vendor_matches": False,
        "flashable": False,
        "results": results,
    }
    print(json.dumps(report, indent=2))
    return 0 if exact == len(PATHS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
