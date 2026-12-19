"""Reconstruct V365 liblp bookkeeping from reviewed stock metadata in memory only."""

from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import sys
from typing import Any

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "vendor"))
from check_vendor_partition_scope import METADATA_START, SECTOR_BYTES, TABLES, inspect_stock_metadata
from stock_super_input import FORMAT, PROJECT_ORDINARY_BYTES, load_project_stock

REGULAR = frozenset(("odm_b", "product_b", "system_b", "system_ext_b", "vendor_b"))
COW = frozenset(("odm_b-cow", "product_b-cow", "system_b-cow"))
# Order and sizes come from usb_flash.log lines 52, 88, 126, 786 and 950.
OPERATIONS = (("system_b", 1291124736), ("system_ext_b", 1357778944),
              ("product_b", 339931136), ("odm_b", 67108864), ("odm_b", 83886080))
STOCK_TABLE_A = "3450b06290a32eca56f3fc8c4a4bbf780521afe1a93caf9ee7d11bec8868dd9f"
STOCK_TABLE_B = "f5558562229acfba9f7a0e11763612cf63261af3684bffb3b65f7b5f1dcccb9d"
STOCK_HEADER_B = "0e4dce48925231283a74f96a120832aef4b511ebb6950d0a7da71d9eb0beaf2b"
STOCK_SIZE = 6442450944
LP_ATTR_READONLY = 1
LP_ATTR_UPDATED = 4
EPHEMERAL_UPDATED_STOCK = LP_ATTR_READONLY | LP_ATTR_UPDATED


def need(cond: bool, why: str) -> None:
    if not cond:
        raise ValueError(why)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _signature(st: os.stat_result) -> tuple[int, ...]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_nlink)


def _safe_stat(st: os.stat_result) -> bool:
    return (stat.S_ISREG(st.st_mode) and st.st_nlink == 1
            and not getattr(st, "st_file_attributes", 0) & 0x400)


def _regular_spans(rows: dict[str, Any], first: int, stop: int, block: int) -> list[tuple[int, int]]:
    spans = []
    for row in rows.values():
        cursor = 0
        for e in row["extents"]:
            size, start = e["bytes"], e.get("physical_offset_bytes")
            need(e["type"] == "linear" and e.get("backing_device") == "super"
                 and type(start) is int and type(size) is int and size > 0
                 and size % block == start % block == 0
                 and first <= start < start + size <= stop and e["logical_offset_bytes"] == cursor,
                 f"{row['name']}: unsupported or malformed physical extent")
            spans.append((start, start + size))
            cursor += size
        need(cursor == row["bytes"], f"{row['name']}: extent size is inconsistent")
    spans.sort()
    need(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), "Overlapping extents in active layout")
    return spans


def _append_extent(extents: list[dict[str, Any]], start: int, logical: int, size: int) -> None:
    prev = extents[-1] if extents else None
    if prev and prev["physical_offset_bytes"] + prev["bytes"] == start:
        prev["bytes"] += size
    else:
        extents.append({"type": "linear", "backing_device": "super", "physical_offset_bytes": start,
                        "logical_offset_bytes": logical, "bytes": size})


def _resize(rows: dict[str, Any], name: str, size: int, first: int, stop: int, block: int) -> None:
    need(name in REGULAR and type(size) is int and 0 < size <= stop and size % block == 0,
         f"Unexpected resize record: {name}")
    row = rows[name]
    old = row["bytes"]
    if size < old:
        cursor, new = 0, []
        for span in row["extents"]:
            take = min(span["bytes"], size - cursor)
            if not take:
                break
            new.append(dict(span, bytes=take))
            cursor += take
        need(cursor == size, f"{name}: not enough logical bytes to trim")
        row["extents"] = new
    elif size > old:
        # Find gaps in current B allocation, including COW reservations.
        # The old A-shaped table is a different view of the same bytes, not spare
        # storage and not a separate capacity obligation.
        cursor, logical = first, old
        for start, finish in _regular_spans(rows, first, stop, block) + [(stop, stop)]:
            take = min(start - cursor, size - logical)
            if take:
                _append_extent(row["extents"], cursor, logical, take)
                logical += take
            if size == logical:
                break
            cursor = finish
        need(logical == size, f"{name}: insufficient physical capacity")
    row["bytes"] = size
    _regular_spans(rows, first, stop, block)


def replay_layout(stock: dict[str, Any], block: int, operations: tuple = OPERATIONS) -> dict[str, Any]:
    """Model only the pinned, single-device, aligned linear layout class."""
    out = deepcopy(stock)
    need(type(block) is int and block >= SECTOR_BYTES and block % SECTOR_BYTES == 0
         and len(out["backing_devices"]) == 1, "Unsupported logical block size or device count")
    device = out["backing_devices"][0]
    stop, first = device["bytes"], device["first_logical_sector"] * SECTOR_BYTES
    need(device["name"] == "super" and device["alignment_bytes"] == block
         and device["alignment_offset_bytes"] == 0 and 0 < first < stop
         and first % block == stop % block == 0, "Unsupported backing device geometry")
    items = out["logical_partitions"]
    rows = {row["name"]: row for row in items}
    groups = out["groups"]
    known_groups = {entry["name"] for entry in groups}
    need(len(items) == len(rows) and set(rows) == REGULAR | COW
         and len(known_groups) == len(groups), "Unexpected stock partition/group roster")
    need(all(p["group"] in known_groups for p in items), "Unknown partition group")
    before_cow = {p: deepcopy(rows[p]) for p in COW}
    _regular_spans(rows, first, stop, block)
    for name, size in operations:
        _resize(rows, name, size, first, stop, block)
        for group in groups:
            group["used_bytes"] = sum(p["bytes"] for p in items if p["group"] == group["name"])
            need(group["maximum_bytes"] == 0 or group["used_bytes"] <= group["maximum_bytes"],
                 f"{group['name']}: group capacity exceeded")
    for name in REGULAR:
        # Static regular-base metadata is not Android's transient snapshot staging
        # view. Preserve READONLY; drop only the historical bookkeeping flag.
        need(rows[name]["attributes_raw"] == EPHEMERAL_UPDATED_STOCK,
             f"{name}: unexpected original partition flags")
        rows[name]["attributes_raw"] = LP_ATTR_READONLY
    need(all(before_cow[p] == rows[p] for p in COW), "COW metadata changed")
    return out


def encode_record(layout: dict[str, Any], header_template: bytes, max_copy_bytes: int) -> bytes:
    """Encode one liblp header/table record, not a physical super image."""
    need(len(header_template) == 256 and struct.unpack_from("<IHHI", header_template)
         == (0x414C5030, 10, 2, 256), "Expected a validated expanded stock header")
    parts, extents, groups, devices = [], [], [], []
    gidx = {r["name"]: idx for idx, r in enumerate(layout["groups"])}
    didx = {r["name"]: idx for idx, r in enumerate(layout["backing_devices"])}
    for part in layout["logical_partitions"]:
        parts.append(TABLES["partitions"].pack(part["name"].encode("ascii"), part["attributes_raw"],
                                              len(extents), len(part["extents"]), gidx[part["group"]]))
        for e in part["extents"]:
            need(e["type"] == "linear", "Only reviewed linear extents can be encoded")
            extents.append(TABLES["extents"].pack(e["bytes"] // SECTOR_BYTES, 0,
                                                 e["physical_offset_bytes"] // SECTOR_BYTES,
                                                 didx[e["backing_device"]]))
    for g in layout["groups"]:
        groups.append(TABLES["groups"].pack(g["name"].encode("ascii"), g["flags_raw"], g["maximum_bytes"]))
    for d in layout["backing_devices"]:
        devices.append(TABLES["devices"].pack(d["first_logical_sector"], d["alignment_bytes"],
                                               d["alignment_offset_bytes"], d["bytes"],
                                               d["name"].encode("ascii"), d["flags_raw"]))
    rows = (parts, extents, groups, devices)
    payload = b"".join(record for entries in rows for record in entries)
    need(len(payload) + len(header_template) <= max_copy_bytes, "Record exceeds metadata reservation")
    header = bytearray(header_template)
    offset = 0
    for index, (entries, codec) in enumerate(zip(rows, TABLES.values())):
        struct.pack_into("<III", header, 80 + index * 12, offset, len(entries), codec.size)
        offset += sum(map(len, entries))
    struct.pack_into("<I", header, 44, len(payload))
    header[48:80] = hashlib.sha256(payload).digest()
    header[12:44] = bytes(32)
    header[12:44] = hashlib.sha256(header).digest()
    return bytes(header) + payload


def build(stock_super: Path) -> dict[str, Any]:
    before = stock_super.lstat()
    need(_safe_stat(before) and before.st_size == STOCK_SIZE, "Expected an ordinary reviewed stock image")
    with stock_super.open("rb", buffering=0) as stream:
        need(_signature(os.fstat(stream.fileno())) == _signature(before), "Stock input changed before read")
        info = inspect_stock_metadata(stream, before.st_size)
        slots = info["layouts_by_metadata_index"]
        need(info["block_bytes"] == 4096 and info["metadata_copy_max_bytes"] == 65536
             and info["metadata_reserved_prefix_bytes"] == 405504 and len(slots) == 3
             and [row["metadata_tables_sha256"] for row in slots]
             == [STOCK_TABLE_A, STOCK_TABLE_B, STOCK_TABLE_A]
             and slots[1]["metadata_header_sha256"] == STOCK_HEADER_B,
             "Original Lenovo 1154 stock metadata did not match the input lock")
        stream.seek(METADATA_START + info["metadata_copy_max_bytes"])
        template = stream.read(256)
        need(digest(template) == STOCK_HEADER_B, "Original stock header did not match the input lock")
        need(_signature(os.fstat(stream.fileno())) == _signature(before)
             and _signature(stock_super.lstat()) == _signature(before), "Stock input changed during read")
    return _replayed(info, template, "external_stock_comparison", info["file_bytes_read"] + len(template))


def build_project_layout() -> dict[str, Any]:
    """Default path: consume only the pinned, project-local ordinary layout records."""
    info, template = load_project_stock()
    result = _replayed(info, template, FORMAT, 0)
    result["stock_source_ordinary_bytes_verified"] = PROJECT_ORDINARY_BYTES
    result["stock_source_windows_verified"] = 14
    result["whole_stock_image_opened"] = False
    result["metadata_only_provenance"] = True
    return result


def _replayed(info: dict[str, Any], template: bytes, stock_input: str, raw_source_bytes: int) -> dict[str, Any]:
    slots = info["layouts_by_metadata_index"]
    need(info["block_bytes"] == 4096 and info["metadata_copy_max_bytes"] == 65536
         and info["metadata_reserved_prefix_bytes"] == 405504 and len(slots) == 3
         and [row["metadata_tables_sha256"] for row in slots] == [STOCK_TABLE_A, STOCK_TABLE_B, STOCK_TABLE_A]
         and slots[1]["metadata_header_sha256"] == STOCK_HEADER_B
         and digest(template) == STOCK_HEADER_B, "Original Lenovo 1154 input does not match the stock pins")
    layout = replay_layout(slots[1], info["block_bytes"])
    record = encode_record(layout, template, info["metadata_copy_max_bytes"])
    return {
        "schema": 1,
        "kind": "stock_only_liblp_metadata_record_not_a_flash_image",
        "stock_input": stock_input,
        "stock_metadata_bytes_read": raw_source_bytes,
        "whole_stock_image_opened": stock_input == "external_stock_comparison",
        "independent_device_a_payload_proven": False,
        "metadata": {
            "active_record_indices": [0, 1],
            "record_hex": record.hex(),
            "record_bytes": len(record),
            "header_sha256": digest(record[:256]),
            "tables_sha256": digest(record[256:]),
            "index2_retained_stock": {
                "header_sha256": slots[2]["metadata_header_sha256"],
                "tables_sha256": slots[2]["metadata_tables_sha256"],
            },
        },
        "operations": OPERATIONS,
        "partition_payload_read": False,
        "reference_input_read": False,
        "whole_super_image_generated": False,
        "release_ready": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock-super", type=Path,
                        help="Explicit original Lenovo 1154 whole-image comparison; not the default input")
    args = parser.parse_args()
    try:
        result = build(args.stock_super) if args.stock_super is not None else build_project_layout()
    except (OSError, ValueError, KeyError, TypeError, UnicodeError, struct.error) as error:
        print(json.dumps({"status": "stock_metadata_build_failed", "error": str(error),
                          "whole_super_image_generated": False, "release_ready": False}, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
