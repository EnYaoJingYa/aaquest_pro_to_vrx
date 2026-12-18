"""Stage a fresh PRODUCT in a non-flashable offline scatter fixture; verify independently."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
from typing import Any, BinaryIO

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parents[2]
for area in ("vendor", "v365", "product_recovery_20261218", "product_contract_20261218"):
    sys.path.insert(0, str(PROJECT / "tests" / area))
from check_product_contract import (CRC_EXTENSION_SHA, EXT4_PY_SHA, STOCK, check_assets,
                                    check_capabilities, ext4_fingerprint, sha256)
from compare_product_layout import LogicalView
from partition_scope import inspect_stock_metadata
from verify_build_metadata import _regular_path

MAGIC = b"VRX-STAGE-NOT-FLASHABLE\0"
HEADER_BYTES = 4096
INITIAL_DATA = 65536
GAP = 32768
CHUNK = 1024 * 1024
ALIGNMENT = 4096
IMAGE_BYTES = 339931136
STOCK_SUPER = "vrx_device_firmware_backup/GeekFlashTool_Readback_20261116195558772/super.img"
STOCK_SIZE = 6442450944
STOCK_B_TABLE_SHA = "f5558562229acfba9f7a0e11763612cf63261af3684bffb3b65f7b5f1dcccb9d"
CANDIDATE_RELPATH = "product/project/out/product/driver/product.candidate.img"
RECIPE_RELPATH = "product/project/out/product/driver/result.json"
PACKAGE = "product.host-test.vrxstage"
DEFAULT_RUN = "run-20261218-product-scatter-v1"


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def anchor(state: os.stat_result) -> tuple[int, int, int, int]:
    return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns


def pinned_build(run: str) -> tuple[Path, str, str]:
    """Accept only the audited PRODUCT-only driver build receipt and its result."""
    require(re.fullmatch(r"run-[a-z0-9][a-z0-9_-]{4,70}", run) is not None, "Invalid build run name")
    prefix = f"out/independent_build/{run}/"
    driver_data = _regular_path(PROJECT, prefix + "result.json").read_bytes()
    driver = json.loads(driver_data)
    recipe_data = _regular_path(PROJECT, prefix + RECIPE_RELPATH).read_bytes()
    recipe = json.loads(recipe_data)
    product = driver["results"]
    require(driver["schema"] == 1 and driver["status"] == "components_built_not_release"
            and driver["mode"] == "components" and driver["exit_code"] == 0
            and driver["readback_used_as_build_input"] is False and driver["device_access"] is False
            and driver["package_created"] is False and driver["full_release_ready"] is False
            and driver["source_dependency_isolation"] == "copied_allowlist_into_fresh_distinct_roots"
            and isinstance(product, list) and len(product) == 1, "Not a fresh stock-only PRODUCT run")
    row = product[0]
    expected = row["sha256"]
    require(row["target"] == "product" and row["artifact"] == "out/product/driver/product.candidate.img"
            and row["bytes"] == IMAGE_BYTES and row["exit_code"] == 0
            and row["receipt_sha256"] == hashlib.sha256(recipe_data).hexdigest()
            and re.fullmatch(r"[0-9a-f]{64}", expected) is not None, "Driver PRODUCT receipt mismatch")
    require(recipe["status"] == "bounded_recipe_passed_not_v365_release"
            and recipe["candidate_sha256"] == expected and recipe["candidate_bytes"] == IMAGE_BYTES
            and recipe["reference_compared"] is False and recipe["originals_unchanged"] is True
            and recipe["security_configuration_changed"] is False and recipe["e2fsck_exit"] == 0
            and recipe["deployable"] is False, "PRODUCT recipe receipt mismatch")
    return _regular_path(PROJECT, prefix + CANDIDATE_RELPATH), expected, hashlib.sha256(driver_data).hexdigest()


def stock_capacity() -> dict[str, Any]:
    """Read real stock geometry only; payload extents and COW are never read."""
    path = _regular_path(PROJECT.parents[2], STOCK_SUPER)
    before = anchor(path.lstat())
    require(before[2] == STOCK_SIZE, "Stock super file size mismatch")
    with path.open("rb") as stream:
        require(anchor(os.fstat(stream.fileno())) == before, "Stock super changed before open")
        meta = inspect_stock_metadata(stream, before[2])
        require(anchor(os.fstat(stream.fileno())) == before, "Stock super changed while reading")
    require(anchor(path.lstat()) == before, "Stock super changed after reading")
    table = meta["layouts_by_metadata_index"][1]
    require(table["metadata_index"] == 1 and table["metadata_tables_sha256"] == STOCK_B_TABLE_SHA,
            "Stock B metadata differs from the pinned original table")
    return capacity_from_layout(meta, table)


def capacity_from_layout(meta: dict[str, Any], table: dict[str, Any]) -> dict[str, Any]:
    """Reject in-place growth unless free group capacity and next physical range both permit it."""
    product = next(p for p in table["logical_partitions"] if p["name"] == "product_b")
    backing = table["backing_devices"][0]
    group = next(g for g in table["groups"] if g["name"] == product["group"])
    start = backing["first_logical_sector"] * 512
    ranges = sorted((e["physical_offset_bytes"], e["physical_offset_bytes"] + e["bytes"], p["name"])
                    for p in table["logical_partitions"] for e in p["extents"] if e["type"] == "linear")
    final = product["extents"][-1]
    require(final["type"] == "linear", "Stock PRODUCT must end in a linear extent")
    product_end = final["physical_offset_bytes"] + final["bytes"]
    cursor = start
    total_free = tail_free = 0
    for a, b, _ in ranges:
        require(cursor <= a < b <= meta["image_bytes"], "Invalid conflicting physical ranges")
        gap = a - cursor
        total_free += gap
        if cursor == product_end:
            tail_free = gap
        cursor = b
    end_free = meta["image_bytes"] - cursor
    total_free += end_free
    if cursor == product_end:
        tail_free = end_free
    growth = max(0, IMAGE_BYTES - product["bytes"])
    group_free = group["maximum_bytes"] - group["used_bytes"] if group["maximum_bytes"] else total_free
    return {"stock_b_table_sha256": table["metadata_tables_sha256"], "metadata_bytes_read": meta["file_bytes_read"],
            "stock_super_bytes": meta["image_bytes"], "stock_product_b_bytes": product["bytes"],
            "candidate_product_bytes": IMAGE_BYTES, "growth_bytes": growth,
            "physical_unallocated_bytes": total_free, "adjacent_free_bytes": tail_free,
            "group_free_bytes": group_free, "in_place_possible": growth <= min(total_free, tail_free, group_free),
            "device_payload_bytes_read": 0, "cow_preserved": True, "stock_bytes_written": 0}


def segments(length: int) -> list[dict[str, Any]]:
    """Use an intentionally artificial segmented host fixture, never an Android layout."""
    require(length >= 2 * ALIGNMENT and length % ALIGNMENT == 0, "Invalid fixture length")
    cut = (length // 2 // ALIGNMENT) * ALIGNMENT
    return [{"type": "linear", "logical_offset_bytes": 0, "bytes": cut, "physical_offset_bytes": INITIAL_DATA},
            {"type": "linear", "logical_offset_bytes": cut, "bytes": length - cut,
             "physical_offset_bytes": INITIAL_DATA + cut + GAP}]


def manifest(length: int, sha: str, driver_sha: str) -> dict[str, Any]:
    return {"schema": 1, "format": "vrx_host_fixture_not_flashable", "scope": "PRODUCT only",
            "length": length, "sha256": sha, "driver_sha256": driver_sha, "segments": segments(length)}


def header(doc: dict[str, Any]) -> bytes:
    data = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("ascii")
    prefix = MAGIC + struct.pack("<I", len(data)) + data
    require(len(prefix) <= HEADER_BYTES, "Fixture header exceeds bounds")
    return prefix.ljust(HEADER_BYTES, b"\0")


def make_fixture(candidate: Path, fixture: Path, doc: dict[str, Any]) -> None:
    """Write only generated PRODUCT bytes plus synthetic header/gaps into a new file."""
    initial = anchor(candidate.lstat())
    require(initial[2] == doc["length"], "Candidate length mismatch")
    candidate_sha = hashlib.sha256()
    with candidate.open("rb") as src, fixture.open("xb") as out:
        require(anchor(os.fstat(src.fileno())) == initial, "Candidate changed before open")
        out.write(header(doc))
        for row in doc["segments"]:
            top = row["physical_offset_bytes"]
            require(out.tell() <= top, "Fixture placement overlap")
            out.write(bytes(top - out.tell()))
            to_copy = row["bytes"]
            while to_copy:
                count = min(CHUNK, to_copy)
                data = src.read(count)
                require(len(data) == count, "Short candidate read")
                out.write(data)
                candidate_sha.update(data)
                to_copy -= len(data)
        require(anchor(os.fstat(src.fileno())) == initial and src.read(1) == b"",
                "Candidate changed while reading")
        require(candidate_sha.hexdigest() == doc["sha256"], "Candidate digest mismatch")
        require(anchor(candidate.lstat()) == initial, "Candidate path changed after reading")


class Ext4View(LogicalView):
    """Provide the read-only peek that the ext4 parser needs."""
    def peek(self, size: int = 0) -> bytes:
        pos = self.tell()
        try:
            return self.read(size)
        finally:
            self.seek(pos)


def check_layout(stream: BinaryIO, size: int, doc: dict[str, Any]) -> Ext4View:
    """Independently reopen and decode fixture layout; compare the entire logical payload."""
    stream.seek(0)
    raw = stream.read(HEADER_BYTES)
    require(len(raw) == HEADER_BYTES and raw.startswith(MAGIC), "Not a host fixture")
    count, = struct.unpack_from("<I", raw, len(MAGIC))
    offset = len(MAGIC) + 4
    require(0 < count <= HEADER_BYTES - offset and not any(raw[offset + count:]), "Invalid header bounds")
    decoded = json.loads(raw[offset:offset + count])
    require(decoded == doc and raw == header(doc), "Unexpected or noncanonical fixture mapping")
    edges = [HEADER_BYTES]
    for row in decoded["segments"]:
        physical = row["physical_offset_bytes"]
        stream.seek(edges[-1])
        pad = stream.read(physical - edges[-1])
        require(len(pad) == physical - edges[-1] and not any(pad), "Invalid fixture padding")
        edges.append(physical + row["bytes"])
    require(size == edges[-1], "Fixture length mismatch")
    view = Ext4View(stream, decoded["segments"])
    sha = hashlib.sha256()
    for data in iter(lambda: view.read(CHUNK - 7), b""):
        sha.update(data)
    require(view.tell() == doc["length"] and sha.hexdigest() == doc["sha256"], "Staged payload mismatch")
    view.seek(0)
    return view


def fixture_path(run: str, *, existing: bool) -> Path:
    relative = f"out/independent_build/{run}/{PACKAGE}"
    if existing:
        return _regular_path(PROJECT, relative)
    validated_receipt = _regular_path(PROJECT, f"out/independent_build/{run}/result.json")
    path = validated_receipt.parent / PACKAGE
    try:
        path.lstat()
    except FileNotFoundError:
        return path
    raise FileExistsError("Refusing to overwrite existing fixture")


def verify_fixture(path: Path, doc: dict[str, Any]) -> dict[str, Any]:
    """Use the real offline feature contract through the assembled fixture mapping."""
    toolchain = PROJECT / "toolchain" / "local" / "python-ext4"
    require(ext4_fingerprint(toolchain) == EXT4_PY_SHA, "Python ext4 reader fingerprint mismatch")
    require(sha256(toolchain / "crcmod/_crcfunext.cp310-win_amd64.pyd") == CRC_EXTENSION_SHA,
            "Python ext4 CRC extension fingerprint mismatch")
    sys.path.insert(0, str(toolchain))
    from ext4 import Volume

    donor = _regular_path(PROJECT, STOCK)
    initial = [anchor(p.lstat()) for p in (path, donor)]
    with path.open("rb") as fixture, donor.open("rb") as stock:
        opened = [anchor(os.fstat(s.fileno())) for s in (fixture, stock)]
        require(opened == initial and stat.S_ISREG(os.fstat(fixture.fileno()).st_mode), "Fixture or donor changed")
        view = check_layout(fixture, initial[0][2], doc)
        require(not fixture.closed, "Unexpected fixture close")
        left, right = Volume(stock), Volume(view)
        features, assets = check_capabilities(left, right), check_assets(left, right)
        fixture.seek(0)
        fixture_digest = hashlib.sha256()
        for chunk in iter(lambda: fixture.read(CHUNK), b""):
            fixture_digest.update(chunk)
        require([anchor(os.fstat(s.fileno())) for s in (fixture, stock)] == initial, "Fixture or donor changed")
    require([anchor(p.lstat()) for p in (path, donor)] == initial, "Fixture or donor path changed")
    return {"fixture_bytes": initial[0][2], "features": features, "assets": assets,
            "scatter_read_matches_generated_product": True, "fixture_sha256": fixture_digest.hexdigest()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("stage", "verify", "stock-fit"))
    parser.add_argument("--run", default=DEFAULT_RUN)
    args = parser.parse_args(argv)
    try:
        fit = stock_capacity()
        if args.mode == "stock-fit":
            print(json.dumps({"scope": "original VRX 1154 B metadata only", "fit": fit}, indent=2))
            return 0 if fit["in_place_possible"] else 1
        candidate, product_sha, driver_sha = pinned_build(args.run)
        doc = manifest(IMAGE_BYTES, product_sha, driver_sha)
        path = fixture_path(args.run, existing=args.mode == "verify")
        if args.mode == "stage":
            make_fixture(candidate, path, doc)
        result = verify_fixture(path, doc)
        print(json.dumps({"status": "nonflashable_product_fixture_passed", "fixture": path.relative_to(PROJECT).as_posix(),
                          "geometry": fit, "fixture_verification": result, "generated_product_sha256": product_sha,
                          "driver_receipt_sha256": driver_sha, "flashable": False, "complete_rom": False,
                          "manual_readback_read": False, "device_access": False, "security_changes": False}, indent=2))
    except (ValueError, OSError, KeyError, StopIteration, TypeError, struct.error) as exc:
        print(json.dumps({"status": "staging_or_verification_rejected", "error": str(exc)}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
