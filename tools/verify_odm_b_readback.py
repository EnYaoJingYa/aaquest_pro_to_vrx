"""Compare an offline ODM_B candidate with the 2026-12-18 manual B-base extent.

This verifier opens the manual super readback read-only and reads only the
ODM_B base extent plus its super metadata.  It is never used as build input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import stat
import sys


PROJECT = Path(__file__).resolve().parents[1]
READBACK = PROJECT / "reference/local/acceptance/20261218/super.img"
TABLE_SHA = "b2f19c047c4154dcd116553a39cb38d5650361fddaa9ec68049785620883fbbb"
EXPECTED_BYTES = 6_442_450_944
ODM_BYTES = 83_886_080
ODM_B_SHA = "eeebc0c84703662648f1e67e7ac2425f333fd6e42d08563193d597f798422fb5"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def stream_sha(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def compare_extent(candidate: Path, super_path: Path, extents: list[dict]) -> bool:
    with candidate.open("rb") as cand, super_path.open("rb", buffering=0) as source:
        for extent in extents:
            remaining = extent["bytes"]
            if extent["type"] == "linear":
                source.seek(extent["physical_offset_bytes"])
            while remaining:
                amount = min(remaining, 4 * 1024 * 1024)
                expected = source.read(amount) if extent["type"] == "linear" else bytes(amount)
                actual = cand.read(amount)
                if actual != expected:
                    return False
                remaining -= amount
        return cand.read(1) == b""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--readback", type=Path, default=READBACK)
    args = parser.parse_args()
    candidate = args.candidate.resolve()
    try:
        sys.path.insert(0, str(PROJECT / "tests/package_validation"))
        from verify_build_metadata import _regular_path

        readback = (_regular_path(PROJECT, READBACK.relative_to(PROJECT).as_posix())
                    if args.readback == READBACK else args.readback.resolve())
        require(candidate.is_file() and candidate.stat().st_size == ODM_BYTES, "Candidate size/type mismatch")
        digest, size = stream_sha(candidate)
        require(digest == ODM_B_SHA, f"Candidate SHA-256 differs: {digest}")
        before = readback.lstat()
        require(stat.S_ISREG(before.st_mode) and before.st_size == EXPECTED_BYTES,
                "Manual readback size/type mismatch")
        sys.dont_write_bytecode = True
        from measure_readback_b_base import _choose, _digest_extents, _slots
        from verify_slot_sizes import DEFAULT_RECEIPT, LIVE_TYPE
        from verify_active_slot import _read_json
        from check_vendor_partition_scope import inspect_stock_metadata

        receipt = _read_json(DEFAULT_RECEIPT)["live"]
        require(receipt["evidence_type"] == LIVE_TYPE and receipt["active_slot"] == "_b",
                "Missing independent B-slot receipt")
        lengths = _slots(receipt["partition_size_bytes"], "_b")
        with readback.open("rb", buffering=0) as stream:
            metadata = inspect_stock_metadata(stream, before.st_size)
            selected, cow_names = _choose(metadata, TABLE_SHA, lengths)
            extents = selected["odm_b"]
            base_digest, logical, physical = _digest_extents(stream, extents)
        require(logical == ODM_BYTES and base_digest == ODM_B_SHA,
                "Manual readback ODM_B extent identity changed")
        require(compare_extent(candidate, readback, extents),
                "Candidate bytes differ from manual ODM_B extent")
        report = {
            "status": "odm_b_matches_20261218_manual_b_base",
            "scope": "ODM_B logical base extent only; COW/runtime/A-slot excluded",
            "candidate": str(candidate),
            "candidate_bytes": size,
            "candidate_sha256": digest,
            "readback": str(readback),
            "readback_metadata_bytes": metadata["file_bytes_read"],
            "odm_b_logical_bytes": logical,
            "odm_b_physical_bytes_read": physical,
            "odm_b_base_sha256": base_digest,
            "byte_equal": True,
            "same_name_cow_present_but_not_read": any(
                value in cow_names for value in ("odm_b-cow", "odm_b_cow")
            ),
            "device_access": False,
            "readback_used_as_build_input": False,
        }
        print(json.dumps(report, indent=2))
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"status": "verification_failed", "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
