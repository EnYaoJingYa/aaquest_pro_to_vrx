"""Verify precisely the ten approved standalone stock inputs; never build or flash."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import NamedTuple

STOCK_DIR = Path(
    r"E:\Gao_Ji\ThinkReality_VRX\vrx_device_firmware_backup\GeekFlashTool_Readback_20261116195558772"
)
STOCK_ID = "GeekFlashTool_Readback_20261116195558772"
RECEIPT = Path(__file__).absolute().with_name("direct_preservation_receipt.json")
RECEIPT_SHA256 = "f45b11f159c88d959bc44d178739553cd45f040613fbe2b2296ed222d8fe12c2"
ALLOWLIST = tuple(f"{p}_{s}" for p in ("boot", "recovery", "dtbo", "dsp", "bluetooth") for s in ("a", "b"))


class StockInput(NamedTuple):
    """One fixed input, addressed relative to the independently selected stock root."""

    label: str
    size: int
    sha256: str


def _reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _folder_chain(path: Path) -> tuple[tuple[int, int], ...]:
    """Reject junctions, symbolic links, and non-folders before touching a blob."""
    identities = []
    for folder in (*reversed(path.parents), path):
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or _reparse(info):
            raise ValueError("Linked or nonordinary input directory")
        identities.append((info.st_dev, info.st_ino))
    return tuple(identities)


def _fingerprint(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


def _check_file(info: os.stat_result, label: str, size: int) -> None:
    if not stat.S_ISREG(info.st_mode) or _reparse(info) or info.st_nlink != 1:
        raise ValueError(f"{label}: expected a standalone regular file, not a link")
    if info.st_size != size:
        raise ValueError(f"{label}: size differs from locked stock input")


def _approved_receipt() -> bytes:
    """Keep the reference pin independent; receipt bytes are metadata, not image inputs."""
    chain = _folder_chain(RECEIPT.parent)
    info = RECEIPT.lstat()
    if not 0 < info.st_size <= 16_384:
        raise ValueError("Receipt size out of bounds")
    _check_file(info, "receipt", info.st_size)
    with RECEIPT.open("rb") as src:
        after_open = os.fstat(src.fileno())
        if _fingerprint(after_open) != _fingerprint(info):
            raise ValueError("Receipt changed before open")
        data = src.read(info.st_size + 1)
    if (_fingerprint(RECEIPT.lstat()) != _fingerprint(info)
            or _folder_chain(RECEIPT.parent) != chain or len(data) != info.st_size):
        raise ValueError("Receipt changed during read")
    normalized = data.replace(b"\r\n", b"\n")
    if hashlib.sha256(normalized).hexdigest() != RECEIPT_SHA256:
        raise ValueError("Receipt fingerprint differs from reviewed version")
    return normalized


def _stock_inventory(data: bytes) -> tuple[StockInput, ...]:
    doc = json.loads(data)
    if (doc["schema"] != 1 or doc["evidence_type"] != "offline_direct_partition_standalone_blob_comparison"
            or doc["stock_reference"] != STOCK_ID or doc["release_verified"] is not False
            or doc["source_metadata_stable"] is not True or doc["identical_pairs"] != len(ALLOWLIST)):
        raise ValueError("Unexpected evidence role, stock source, or coverage")
    inventory = {}
    for row in doc["partitions"]:
        label, size, digest = row["label"], row["bytes_each"], row["stock_sha256"]
        if (label not in ALLOWLIST or label in inventory or type(size) is not int or size <= 0
                or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                or row["identical"] is not True or row["manual_sha256"] != digest):
            raise ValueError("Unexpected, incomplete, or nonmatching stock inventory")
        inventory[label] = StockInput(label, size, digest)
    if set(inventory) != set(ALLOWLIST):
        raise ValueError("Missing reviewed stock inputs")
    return tuple(inventory[label] for label in ALLOWLIST)


def _hash_stock(path: Path, initial: os.stat_result, item: StockInput) -> str:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb", buffering=0) as src:
        info = os.fstat(src.fileno())
        _check_file(info, item.label, item.size)
        if _fingerprint(info) != _fingerprint(initial):
            raise ValueError(f"{item.label}: changed before hashing")
        # Bound the read to the approved length even if the file grows.
        while total < item.size:
            block = src.read(min(4 * 1024 * 1024, item.size - total))
            if not block:
                break
            total += len(block)
            digest.update(block)
        if total != item.size or _fingerprint(os.fstat(src.fileno())) != _fingerprint(initial):
            raise ValueError(f"{item.label}: changed during hashing")
    return digest.hexdigest()


def _measure(directory: Path, inventory: tuple[StockInput, ...]) -> list[dict[str, int | str]]:
    if tuple(item.label for item in inventory) != ALLOWLIST:
        raise ValueError("Unapproved partition inventory")
    chain = _folder_chain(directory)
    pending = []
    for item in inventory:
        path = directory / f"{item.label}.img"
        initial = path.lstat()
        _check_file(initial, item.label, item.size)
        pending.append((item, path, initial))
    plan = []
    for item, path, initial in pending:
        if _hash_stock(path, initial, item) != item.sha256:
            raise ValueError(f"{item.label}: SHA-256 differs from locked stock input")
        plan.append({
            "partition": item.label, "stock_file": path.name, "bytes": item.size,
            "sha256": item.sha256, "role": "preservation_input_only",
        })
    for item, path, initial in pending:
        after = path.lstat()
        _check_file(after, item.label, item.size)
        if _fingerprint(after) != _fingerprint(initial):
            raise ValueError(f"{item.label}: changed during inventory verification")
    if _folder_chain(directory) != chain:
        raise ValueError("Stock directory changed during verification")
    return plan


def verify_explicit_stock(directory: Path) -> dict:
    """Return verified stock-relative inputs; reject unapproved roots before reading."""
    if directory != STOCK_DIR or not directory.is_absolute():
        raise ValueError("Select the approved original VRX 1154 directory, not a target/readback")
    plan = _measure(directory, _stock_inventory(_approved_receipt()))
    return {
        "schema": 1, "status": "verified_preservation_input_plan",
        "stock_reference": STOCK_ID, "evidence_sha256": RECEIPT_SHA256,
        "scope": "ten_direct_stock_inputs_only",
        "readback_payload_read": False, "build_verified": False, "release_verified": False,
        "flash_or_device_activity": False, "inputs": plan,
    }


def main() -> int:
    """Emit one JSON object on success or verification failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = verify_explicit_stock(args.stock_dir)
    except OSError as exc:
        print(json.dumps({"status": "preservation_inputs_not_verified", "reason": type(exc).__name__}))
        return 1
    except (ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "preservation_inputs_not_verified", "reason": str(exc)}))
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
