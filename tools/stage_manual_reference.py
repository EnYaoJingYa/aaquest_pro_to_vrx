"""Stage the 2026-12-18 manual super for offline acceptance, or verify it locally."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference_files import ROOT, digest, directory, materialize, ordinary, require

CAPTURE = "GeekFlashTool_Readback_20261218033102366"
TARGET = ROOT / "reference/local/acceptance/20261218/super.img"
SIZE = 6_442_450_944
SHA256 = "abf4eed4d274c9e9536098d4c24b200927c476b6e0d5625817f4f826ad09eccb"
MTIME_NS = 1797536049455930700  # tests/package_validation/readback_b_base_receipt.json


def stamp(path: Path) -> tuple[int, ...]:
    info = ordinary(path)
    require(info.st_size == SIZE, f"Unexpected size: {path}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def stage(source: Path | None) -> str:
    """Never replace an existing reference. Only --source may read outside the project."""
    if source is not None:
        require(source.is_absolute() and not source.drive.startswith("\\\\")
                and ".." not in source.parts and source.parts[-2:] == (CAPTURE, "super.img"),
                "Expected an absolute local path to the designated capture")
        for parent in reversed(source.parents):
            ordinary(parent, directory=True)
        before = stamp(source)
        require(before[3] == MTIME_NS, "Source timestamp differs from the original receipt")

    directory(TARGET.parent, create=source is not None)
    if source is None or os.path.lexists(TARGET):
        local = stamp(TARGET)
        require(local[3] == MTIME_NS and ordinary(TARGET).st_nlink == 1,
                "Expected a standalone copy with the original timestamp")
        require(digest(TARGET) == SHA256 and stamp(TARGET) == local, "Local reference mismatch")
        if source is not None:
            require(before[:2] != local[:2] and digest(source) == SHA256 and stamp(source) == before,
                    "Original is not independent, changed or differs from the pin")
        return "verified"

    with tempfile.TemporaryDirectory(dir=TARGET.parent) as tmp:
        pending = Path(tmp) / TARGET.name
        with source.open("rb") as stream:
            # materialize hashes the input stream and independently re-reads the output.
            copied = materialize(pending, iter(lambda: stream.read(4 << 20), b""), SIZE, verify=False)
        require(copied == SHA256 and stamp(source) == before, "Original changed or differs from the pin")
        os.utime(pending, ns=(pending.stat().st_atime_ns, MTIME_NS))
        require(stamp(pending)[3] == MTIME_NS, "Cannot preserve the receipt timestamp")
        # Publish only verified bytes, without replacing a concurrent writer's file.
        if os.name == "nt":
            pending.rename(TARGET)
        else:
            os.link(pending, TARGET)
            pending.unlink()
    return "staged_and_verified"


def check_base() -> dict:
    """Check only the five B bases, independently of historical build paths."""
    sys.path.insert(0, str(ROOT / "tests/package_validation"))
    from measure_readback_b_base import inspect_regular_b_base
    from verify_full_offline_candidate import _pinned

    receipt = _pinned("b")
    measured = inspect_regular_b_base(receipt["approved_metadata_tables_sha256"])
    # Candidate observations belong to the build available at measurement time.
    for key in ("source_bytes", "readback_mtime_ns", "evidence_type", "metadata_index",
                "independent_fastbootd_slot", "allocated_cow_names_excluded"):
        require(measured[key] == receipt[key], f"Readback receipt mismatch: {key}")
    actual = measured["partitions"]
    require(actual.keys() == receipt["partitions"].keys(), "B partition set changed")
    for name, pin in receipt["partitions"].items():
        for key in ("logical_bytes", "base_sha256", "physical_bytes_read",
                    "same_name_cow_present_but_not_read"):
            require(actual[name][key] == pin[key], f"Receipt mismatch: {name} {key}")
    return {"status": "five_b_bases_verified", "origin": CAPTURE, "role": "verification_only",
            "cow_merged": False, "runtime_validated": False,
            "base_sha256": {name: row["base_sha256"] for name, row in actual.items()}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--source", type=Path, help="Absolute original super.img path for initial staging")
    actions.add_argument("--check-base", action="store_true", help="Check five B bases against the pinned receipt")
    args = parser.parse_args()
    try:
        if args.check_base:
            print(json.dumps(check_base()))
            return 0
        status = stage(args.source)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}))
        return 1
    print(json.dumps({"status": status, "origin": CAPTURE, "path": TARGET.relative_to(ROOT).as_posix(),
                      "bytes": SIZE, "sha256": SHA256, "role": "verification_only"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
