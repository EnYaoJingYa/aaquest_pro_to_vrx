"""Stage the original, unchanged A/B partitions into a standalone output.

This is an offline partial build. It has no target image input and cannot flash.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).absolute().parents[1]
sys.path.insert(0, str(ROOT / "tests/v365_ab_reference"))
import verify_preservation_inputs as stock

CHUNK = 4 * 1024 * 1024
ADDITIONAL_RECEIPT_PIN = '7c428e8597b14aaa83ef0907928f44623fbda169918134a809c9c068fdca0ca7'

EXTRA_ALLOWLIST = tuple(
    f"{part}_{slot}" for part in ("aop", "qupfw", "modem", "vm-linux", "vm-system") for slot in ("a", "b")
)


def manifest_inventory() -> tuple[stock.StockInput, ...]:
    """Load the ten existing pins plus ten independently verified stock pins."""
    base = stock._stock_inventory(stock._approved_receipt())
    extra_path = ROOT / "tests/v365_ab_reference/additional_stock_firmware_receipt.json"
    stock._folder_chain(extra_path.parent)
    info = extra_path.lstat()
    if not 0 < info.st_size < 8192:
        raise ValueError("Additional stock receipt size is invalid")
    stock._check_file(info, "additional stock receipt", info.st_size)
    with extra_path.open("rb") as stream:
        if stock._fingerprint(os.fstat(stream.fileno())) != stock._fingerprint(info):
            raise ValueError("Additional stock receipt changed before open")
        data = stream.read(info.st_size + 1)
    if stock._fingerprint(extra_path.lstat()) != stock._fingerprint(info):
        raise ValueError("Additional stock receipt changed during read")
    data = data.replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != ADDITIONAL_RECEIPT_PIN:
        raise ValueError("Additional stock receipt is not the reviewed version")
    doc = json.loads(data)
    rows = doc["partitions"]
    if (
        doc["schema"] != 1
        or doc["source"] != "VRX 1154 stock"
        or tuple(row["partition"] for row in rows) != EXTRA_ALLOWLIST
    ):
        raise ValueError("Additional stock receipt has incomplete coverage")
    inventory = []
    for row in rows:
        length = row["bytes"]
        digest = row["sha256"]
        if (
            type(length) is not int
            or length <= 0
            or re.fullmatch("[0-9a-f]{64}", digest) is None
            or digest != row["readback_sha256"]
        ):
            raise ValueError("Additional receipt record does not match readback")
        inventory.append(stock.StockInput(row["partition"], length, digest))
    return base + tuple(inventory)


def copy_verified(src: Path, dst: Path, item: stock.StockInput) -> None:
    """Copy only verified input bytes, then read the produced file back."""
    initial = src.lstat()
    stock._check_file(initial, item.label, item.size)
    fingerprint = stock._fingerprint(initial)
    source_digest = hashlib.sha256()
    remaining = item.size
    with src.open("rb") as origin, dst.open("xb") as output:
        if stock._fingerprint(os.fstat(origin.fileno())) != fingerprint:
            raise ValueError(f"{item.label}: source replaced before copy")
        while remaining:
            chunk = origin.read(min(CHUNK, remaining))
            if not chunk:
                raise ValueError(f"{item.label}: source ended early")
            output.write(chunk)
            source_digest.update(chunk)
            remaining -= len(chunk)
        if (
            origin.read(1)
            or stock._fingerprint(os.fstat(origin.fileno())) != fingerprint
            or source_digest.hexdigest() != item.sha256
        ):
            raise ValueError(f"{item.label}: source integrity check failed")
        output.flush()
        os.fsync(output.fileno())
    if stock._fingerprint(src.lstat()) != fingerprint:
        raise ValueError(f"{item.label}: source changed during copy")
    current = dst.lstat()
    stock._check_file(current, item.label, item.size)
    if stock._hash_stock(dst, current, item) != item.sha256:
        raise ValueError(f"{item.label}: output integrity check failed")


def stage(run_name: str) -> dict:
    """Publish an output receipt only after all twenty copies pass verification."""
    if not re.fullmatch(r"stock-[a-z0-9][a-z0-9-]{0,55}", run_name):
        raise ValueError("Use a fresh run name of the form stock-example")
    inventory = manifest_inventory()
    source = stock.STOCK_DIR
    original_chain = stock._folder_chain(source)
    # Validate the complete input set before creating any output.
    for item in inventory:
        stock._check_file(
            (source / f"{item.label}.img").lstat(), item.label, item.size
        )
    out = ROOT / "out"
    stock._folder_chain(out)
    target = out / run_name
    target.mkdir(exist_ok=False)
    target_chain = stock._folder_chain(target)
    for item in inventory:
        if stock._folder_chain(target) != target_chain:
            raise ValueError("Output directory changed during build")
        name = f"{item.label}.img"
        copy_verified(source / name, target / name, item)
    if (
        stock._folder_chain(source) != original_chain
        or stock._folder_chain(target) != target_chain
    ):
        raise ValueError("Input or output directory changed during build")
    report = {
        "status": "stock_partitions_staged",
        "source": stock.STOCK_ID,
        "source_role": "original_vrx_1154_only",
        "readback_as_input": False,
        "complete_rom": False,
        "flash_package": False,
        "outputs": [
            {"file": f"{item.label}.img", "bytes": item.size, "sha256": item.sha256}
            for item in inventory
        ],
    }
    with (target / "result.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    return report


def main() -> int:
    """Return a nonzero exit code on any partial or failed staging run."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(stage(args.run_name)))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"status": "not_staged", "reason": str(error)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
