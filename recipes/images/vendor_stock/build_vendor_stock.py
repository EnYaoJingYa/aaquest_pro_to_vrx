"""Generate only a nonrelease baseline from the pinned original Lenovo vendor partition."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from typing import Any, BinaryIO, Iterator

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(PROJECT / "tests/vendor"), str(PROJECT / "recipes/images/product_b")]
from check_vendor_baseline import _read_ext4_files, _validate_fixture
from build_product_b import CRC_EXTENSION_SHA, EXT4_PY_SHA, TOOLS, ext4_fingerprint, sha256

# The former build extracted the B extent from a workspace-external whole super.
# This same original partition is now fixed under the project and verified in full.
STOCK_SOURCE = "inputs/vrx_1154/partitions/vrx_vendor_b.img"
STOCK_SUPER_BYTES = 6442450944
STOCK_B_TABLE_SHA = "f5558562229acfba9f7a0e11763612cf63261af3684bffb3b65f7b5f1dcccb9d"
STOCK_VENDOR_BYTES = 874868736
STOCK_VENDOR_SHA = "684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b"
CURRENT_REF_SHA = "03a0a759e7373c14ba8507f06a355cf2a0f3a9f52b9ad93021cac39cb5ed15eb"
STOCK_VENDOR_START = 3519021056
REPARSE = 0x400
BUFFER = 4 * 1024 * 1024


def require(condition: bool, message: str) -> None:
    """Reject unsupported scenarios rather than publish an ambiguous candidate."""
    if not condition:
        raise ValueError(message)


def checked_path(path: Path, is_file: bool = True) -> Path:
    """Reject symlinks and junctions in the full local path."""
    require(path.is_absolute(), "Absolute local path required")
    for current in (*reversed(path.parents), path):
        attrs = current.lstat()
        want_file = is_file and current == path
        require(not getattr(attrs, "st_file_attributes", 0) & REPARSE and not stat.S_ISLNK(attrs.st_mode),
                "Linked path not accepted")
        require(stat.S_ISREG(attrs.st_mode) if want_file else stat.S_ISDIR(attrs.st_mode), "Unexpected file type")
    return path


def fingerprint(stats: os.stat_result) -> tuple[int, int, int, int]:
    """Use file identity, size and mtime to detect input exchange between reads."""
    return stats.st_dev, stats.st_ino, stats.st_size, stats.st_mtime_ns


def select_stock_extent(metadata: dict[str, Any]) -> dict[str, Any]:
    """Validate the historical extraction descriptor; the build does not open super."""
    require(metadata["image_bytes"] == STOCK_SUPER_BYTES and metadata["block_bytes"] == 4096,
            "Unexpected stock super geometry")
    rows = [item for item in metadata["layouts_by_metadata_index"] if item["metadata_index"] == 1]
    require(len(rows) == 1, "Original B metadata missing or ambiguous")
    table = rows[0]
    require(table["primary_backup_identical"] is True and table["metadata_tables_sha256"] == STOCK_B_TABLE_SHA,
            "The input is not the pinned original VRX 1154 B table")
    vendors = [item for item in table["logical_partitions"] if item["name"] == "vendor_b"]
    require(len(vendors) == 1, "Original vendor B mapping missing or ambiguous")
    extent = {"logical_offset_bytes": 0, "bytes": STOCK_VENDOR_BYTES, "type": "linear", "backing_device": "super",
              "physical_offset_bytes": STOCK_VENDOR_START}
    row = vendors[0]
    require(row["bytes"] == STOCK_VENDOR_BYTES and row["attributes_raw"] == 5
            and row["group"] == "qti_dynamic_partitions_b" and row["extents"] == [extent],
            "Unexpected original vendor B extent")
    require(STOCK_VENDOR_START >= metadata["metadata_reserved_prefix_bytes"]
            and STOCK_VENDOR_START + STOCK_VENDOR_BYTES <= metadata["image_bytes"], "Range outside stock data region")
    return extent


def copy_and_hash(source: BinaryIO, output: BinaryIO | None, start: int, count: int) -> str:
    """Stream exactly one bounded partition, never entire super or personal data."""
    require(start >= 0 and count > 0, "Invalid partition bounds")
    source.seek(start)
    digest = hashlib.sha256()
    remaining = count
    while remaining:
        width = min(BUFFER, remaining)
        block = source.read(width)
        require(len(block) == width, "Truncated extent")
        digest.update(block)
        if output is not None:
            require(output.write(block) == width, "Incomplete candidate write")
        remaining -= width
    return digest.hexdigest()


@contextmanager
def verified_stock_input(project: Path, size: int, expected_sha256: str) -> Iterator[BinaryIO]:
    """Open only the exact project-local original; no absolute or backup fallback."""
    path = checked_path(project / STOCK_SOURCE)
    before = fingerprint(path.lstat())
    require(before[2] == size, "Original project-local vendor length is wrong")
    with path.open("rb") as source:
        require(before == fingerprint(os.fstat(source.fileno())), "Original vendor replaced before opening")
        require(copy_and_hash(source, None, 0, size) == expected_sha256, "Stock vendor SHA-256 mismatch")
        yield source
        require(before == fingerprint(os.fstat(source.fileno())) == fingerprint(path.lstat()),
                "Original vendor identity or timestamps changed")


def build(run_name: str) -> dict[str, Any]:
    """Generate a fresh host-side artifact and validate it before writing receipt."""
    require(re.fullmatch(r"[a-z][a-z0-9-]{0,63}", run_name) is not None, "Invalid run name")
    tools = checked_path(PROJECT / "toolchain/local/ext4", is_file=False)
    ext4_root = checked_path(PROJECT / "toolchain/local/python-ext4", is_file=False)
    require(ext4_fingerprint(ext4_root) == EXT4_PY_SHA, "Unrecognized ext4 reader")
    require(sha256(checked_path(ext4_root / "crcmod/_crcfunext.cp310-win_amd64.pyd")) == CRC_EXTENSION_SHA,
            "Unrecognized CRC dependency")
    for name, expected in TOOLS.items():
        require(sha256(checked_path(tools / name)) == expected, f"Tool pin mismatch: {name}")
    fixture_path = checked_path(PROJECT / "tests/vendor/vrx_1154_vendor_baseline.json")
    fixture = _validate_fixture(json.loads(fixture_path.read_text(encoding="utf-8")))
    require((fixture["image_bytes"], fixture["image_sha256"]) == (STOCK_VENDOR_BYTES, STOCK_VENDOR_SHA),
            "Factory baseline fixture misaligned")
    sys.path.insert(0, str(ext4_root))
    with verified_stock_input(PROJECT, STOCK_VENDOR_BYTES, STOCK_VENDOR_SHA) as source:
        out_base = checked_path(PROJECT / "out", is_file=False) / "vendor-stock"
        out_base.mkdir(exist_ok=True)
        checked_path(out_base, is_file=False)
        out = out_base / run_name
        out.mkdir()  # Concurrent runs and retries must not overwrite an output.
        path = out / "vendor.stock-baseline.img"
        with path.open("xb") as target:
            require(copy_and_hash(source, target, 0, STOCK_VENDOR_BYTES) == STOCK_VENDOR_SHA,
                    "Original changed during copy")
    require(path.stat().st_size == STOCK_VENDOR_BYTES and sha256(path) == STOCK_VENDOR_SHA, "Reopen identity failed")
    checked = subprocess.run([str(tools / "e2fsck.exe"), "-fn", str(path)], cwd=tools, capture_output=True,
                             timeout=120, check=False)
    (out / "e2fsck.log").write_bytes(checked.stdout + checked.stderr)
    require(checked.returncode == 0 and sha256(path) == STOCK_VENDOR_SHA, "Read-only filesystem check failed")
    with path.open("rb") as stream:
        hardware = _read_ext4_files(stream, fixture)
    require(not hardware["mismatches"], "One or more verified factory hardware files differ")
    receipt: dict[str, Any] = {
        "schema": 1, "status": "verified_stock_baseline_not_current_vendor",
        "inputs": [STOCK_SOURCE], "physical_range": None,
        "input_kind": "pinned_preextracted_original_lenovo_vrx_1154_vendor_b",
        "image": path.name, "bytes": STOCK_VENDOR_BYTES, "sha256": STOCK_VENDOR_SHA,
        "read_only_e2fsck_exit": checked.returncode, "hardware_files_matched": hardware["matches"],
        "reference_receipt_sha256_value": CURRENT_REF_SHA, "matches_current_vendor": STOCK_VENDOR_SHA == CURRENT_REF_SHA,
        "current_readback_opened": False, "preextracted_vendor_input": True, "protected_changes_applied": False,
        "device_accessed": False, "release": False, "flash_package": False,
    }
    (out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt


def main() -> int:
    """Generate the isolated image and print the receipt on success."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", required=True)
    arguments = parser.parse_args()
    try:
        print(json.dumps(build(arguments.run_name), indent=2))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())