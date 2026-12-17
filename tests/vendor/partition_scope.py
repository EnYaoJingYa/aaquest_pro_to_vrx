"""Validate only AOSP liblp metadata from a local raw stock super image.

Based on the AOSP liblp metadata_format.h and utility.cpp format definitions.
No partition contents are read. Success is not a live or V365 layout verdict.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
from typing import Any, BinaryIO

SECTOR_BYTES = 512
GEOMETRY_BLOCK = 4096
METADATA_START = 3 * GEOMETRY_BLOCK
READ_LIMIT_BYTES = 1 << 20
GEOMETRY = struct.Struct("<II32sIII")
DESCRIPTOR = struct.Struct("<III")
TABLES = {
    "partitions": struct.Struct("<36sIIII"),
    "extents": struct.Struct("<QIQI"),
    "groups": struct.Struct("<36sIQ"),
    "devices": struct.Struct("<QIIQ36sI"),
}
NAME_RE = re.compile(rb"[A-Za-z0-9_.-]{1,36}")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


class _MetadataReader:
    """Constrain reads to the reserved prefix and a strict byte budget."""

    def __init__(self, stream: BinaryIO, image_bytes: int) -> None:
        self.stream = stream
        self.image_bytes = image_bytes
        self.read_ceiling = METADATA_START
        self.bytes_read = 0

    def read(self, offset: int, count: int) -> bytes:
        _require(0 <= offset <= offset + count <= min(self.image_bytes, self.read_ceiling),
                 "Requested range lies outside the allowed metadata prefix.")
        _require(self.bytes_read + count <= READ_LIMIT_BYTES, "Metadata read budget exceeded.")
        self.stream.seek(offset)
        result = self.stream.read(count)
        self.bytes_read += len(result)
        _require(len(result) == count, "Metadata range is truncated.")
        return result


def _name(field: bytes) -> str:
    value, _, pad = field.partition(b"\0")
    _require(not any(pad) and NAME_RE.fullmatch(value) is not None, "Invalid or empty metadata name.")
    return value.decode("ascii")


def _unique(records: list[dict[str, Any]], field: str) -> None:
    keys = {item[field] for item in records}
    _require(len(keys) == len(records), f"Duplicate metadata {field}.")


def _geometry(reader: _MetadataReader, offset: int) -> tuple[int, int, int]:
    raw = reader.read(offset, GEOMETRY.size)
    magic, struct_size, digest, copy_bytes, slots, block_bytes = GEOMETRY.unpack(raw)
    _require(magic == 0x616C4467 and struct_size == GEOMETRY.size, "Invalid liblp geometry magic or size.")
    _require(hashlib.sha256(raw[:8] + bytes(32) + raw[40:]).digest() == digest,
             "Geometry SHA-256 mismatch.")
    _require(256 <= copy_bytes <= READ_LIMIT_BYTES and copy_bytes % SECTOR_BYTES == 0,
             "Metadata copy size is not supported or sector aligned.")
    _require(1 <= slots <= 8 and SECTOR_BYTES <= block_bytes <= READ_LIMIT_BYTES
             and block_bytes % SECTOR_BYTES == 0, "Invalid metadata slot count or logical block size.")
    return copy_bytes, slots, block_bytes


def _table_records(header: bytes, tables: bytes) -> dict[str, list[tuple[Any, ...]]]:
    result, used = {}, []
    for index, (name, codec) in enumerate(TABLES.items()):
        start, count, entry_bytes = DESCRIPTOR.unpack_from(header, 80 + index * DESCRIPTOR.size)
        finish = start + count * entry_bytes
        _require(entry_bytes == codec.size and start <= finish <= len(tables),
                 f"{name} descriptor is out of bounds or the row size is unsupported.")
        if count > 0:
            used.append((start, finish))
        result[name] = list(codec.iter_unpack(tables[start:finish]))
    stop = 0
    for start, finish in sorted(used):
        _require(start == stop, "Metadata tables overlap or have an unexpected gap.")
        stop = finish
    _require(stop == len(tables), "Metadata tables do not account for all declared bytes.")
    return result


def _decode_layout(rows: dict[str, list[tuple[Any, ...]]], block_bytes: int, metadata_end: int,
                   image_bytes: int, minor: int) -> dict[str, Any]:
    devices = [
        {"name": _name(name), "bytes": size, "first_logical_sector": first,
         "alignment_bytes": alignment, "alignment_offset_bytes": align_offset, "flags_raw": flags}
        for first, alignment, align_offset, size, name, flags in rows["devices"]
    ]
    _require(len(devices) == 1 and devices[0]["bytes"] == image_bytes,
             "Only a single backing device matching the local raw image is supported.")
    first_available = devices[0]["first_logical_sector"] * SECTOR_BYTES
    _require(metadata_end <= first_available <= image_bytes and first_available % block_bytes == 0,
             "Metadata overlaps allocatable sectors or the backing device is inconsistent.")
    groups = [{"name": _name(name), "maximum_bytes": limit, "used_bytes": 0, "flags_raw": flags}
              for name, flags, limit in rows["groups"]]
    _unique(groups, "name")
    _require(bool(groups), "Missing partition group table.")
    partitions = []
    used_extent_ids: set[int] = set()
    physical_ranges = []
    all_extents = rows["extents"]
    for name_field, attrs, first, count, group_id in rows["partitions"]:
        name = _name(name_field)
        valid_attributes = 0x0F if minor >= 1 else 0x03
        _require(attrs & ~valid_attributes == 0, f"Unknown partition attributes for {name}.")
        _require(group_id < len(groups) and first + count <= len(all_extents),
                 f"Invalid group or extent indices for {name}.")
        extents = []
        logical_offset = 0
        for index in range(first, first + count):
            _require(index not in used_extent_ids, "An extent record has multiple owners.")
            used_extent_ids.add(index)
            sectors, kind, physical_sector, source_id = all_extents[index]
            size = sectors * SECTOR_BYTES
            _require(size > 0 and size % block_bytes == 0, f"Invalid extent length for {name}.")
            record = {"logical_offset_bytes": logical_offset, "bytes": size}
            if kind == 0:
                _require(source_id < len(devices), f"Invalid backing-device index for {name}.")
                start = physical_sector * SECTOR_BYTES
                end = start + size
                _require(first_available <= start < end <= image_bytes and start % block_bytes == 0,
                         f"A physical extent overlaps metadata, is misaligned, or is out of bounds: {name}.")
                physical_ranges.append((start, end, name))
                record.update({"type": "linear", "backing_device": devices[source_id]["name"],
                               "physical_offset_bytes": start})
            elif kind == 1:
                _require(physical_sector == 0 and source_id == 0, f"Invalid zero-extent target for {name}.")
                record["type"] = "zero"
            else:
                raise ValueError(f"Unsupported extent type for {name}.")
            extents.append(record)
            logical_offset += size
        groups[group_id]["used_bytes"] += logical_offset
        partitions.append({"name": name, "group": groups[group_id]["name"], "bytes": logical_offset,
                           "attributes_raw": attrs, "extents": extents})
    _unique(partitions, "name")
    _require(len(used_extent_ids) == len(all_extents), "Unreferenced extent entries.")
    previous_end = first_available
    for start, end, name in sorted(physical_ranges):
        _require(start >= previous_end, f"Physical extents overlap in this metadata copy: {name}.")
        previous_end = end
    for group in groups:
        limit, used = group["maximum_bytes"], group["used_bytes"]
        _require(limit == 0 or used <= limit, f"Group exceeds declared capacity: {group['name']}.")
    return {"backing_devices": devices, "groups": groups, "logical_partitions": partitions}


def _copy(reader: _MetadataReader, offset: int, copy_bytes: int, block_bytes: int,
          metadata_end: int) -> dict[str, Any]:
    base = reader.read(offset, 128)
    magic, major, minor, size = struct.unpack_from("<IHHI", base)
    _require(magic == 0x414C5030 and major == 10 and minor in (0, 1, 2), "Unsupported liblp header.")
    _require(size == (256 if minor == 2 else 128), "Unexpected liblp header size.")
    header = base + reader.read(offset + len(base), size - len(base))
    _require(hashlib.sha256(header[:12] + bytes(32) + header[44:]).digest() == header[12:44],
             "Metadata header SHA-256 mismatch.")
    tables_bytes, = struct.unpack_from("<I", header, 44)
    _require(0 < tables_bytes <= copy_bytes - size, "Metadata tables exceed their copy or are empty.")
    tables = reader.read(offset + size, tables_bytes)
    _require(hashlib.sha256(tables).digest() == header[48:80], "Metadata tables SHA-256 mismatch.")
    layout = _decode_layout(_table_records(header, tables), block_bytes, metadata_end,
                            reader.image_bytes, minor)
    return {
        "version": f"{major}.{minor}",
        "metadata_header_sha256": hashlib.sha256(header).hexdigest(),
        "metadata_tables_sha256": hashlib.sha256(tables).hexdigest(),
        **layout,
    }


def inspect_stock_metadata(stream: BinaryIO, image_bytes: int) -> dict[str, Any]:
    """Read both geometry copies and paired metadata tables without reading extents."""
    reader = _MetadataReader(stream, image_bytes)
    geometry = _geometry(reader, GEOMETRY_BLOCK)
    _require(_geometry(reader, 2 * GEOMETRY_BLOCK) == geometry, "Primary and backup geometry differ.")
    copy_bytes, slots, block_bytes = geometry
    metadata_end = METADATA_START + 2 * slots * copy_bytes
    _require(metadata_end <= min(image_bytes, READ_LIMIT_BYTES), "Metadata reservation exceeds the fixed limit.")
    reader.read_ceiling = metadata_end
    layouts = []
    for index in range(slots):
        primary_start = METADATA_START + index * copy_bytes
        backup_start = METADATA_START + (slots + index) * copy_bytes
        primary = _copy(reader, primary_start, copy_bytes, block_bytes, metadata_end)
        backup = _copy(reader, backup_start, copy_bytes, block_bytes, metadata_end)
        _require(primary == backup, f"Validated primary and backup differ for metadata index {index}.")
        layouts.append({"metadata_index": index, "primary_backup_identical": True, **primary})
    return {
        "scope": "stock_reference_super_metadata_only",
        "image_bytes": image_bytes,
        "metadata_slots": slots,
        "block_bytes": block_bytes,
        "metadata_copy_max_bytes": copy_bytes,
        "metadata_reserved_prefix_bytes": metadata_end,
        "file_bytes_read": reader.bytes_read,
        "active_slot": "not_inferred",
        "layouts_by_metadata_index": layouts,
    }


def main(argv: list[str] | None = None) -> int:
    """Print JSON, returning nonzero for inaccessible or invalid input."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock_super", type=Path, help="Approved local stock super.img as a regular raw file")
    args = parser.parse_args(argv)
    try:
        _require(args.stock_super.is_file() and not args.stock_super.is_symlink(),
                 "Use a local regular raw image file (no device, archive or symlink).")
        with args.stock_super.open("rb", buffering=0) as stream:
            entry = os.fstat(stream.fileno())
            _require(stat.S_ISREG(entry.st_mode), "Input is not a regular file.")
            result = inspect_stock_metadata(stream, entry.st_size)
    except (OSError, UnicodeError, ValueError, struct.error) as exc:
        print(json.dumps({"status": "metadata_validation_error", "error": str(exc)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
