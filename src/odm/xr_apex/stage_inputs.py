"""Stage raw partition images for the Quest v74 to VRX port on the PC."""

import argparse
import bz2
import hashlib
import json
import lzma
from pathlib import Path
import shutil
import struct


HERE = Path(__file__).resolve().parent
DYNAMIC = ("system", "system_ext", "product", "vendor", "odm")
SYSTEM = DYNAMIC[:3]
SECTOR = 512
CHUNK = 4 * 1024 * 1024


def read_exact(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError(f"Expected {size} bytes, read {len(data)}")
    return data


def varint(data, offset):
    value = 0
    for shift in range(0, 64, 7):
        byte = data[offset]
        offset += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, offset
    raise ValueError("Invalid protobuf varint")


def protobuf(data):
    fields = {}
    offset = 0
    while offset < len(data):
        tag, offset = varint(data, offset)
        field, wire = divmod(tag, 8)
        if wire == 0:
            value, offset = varint(data, offset)
        else:
            width = 0
            if wire == 2:
                width, offset = varint(data, offset)
            elif wire in (1, 5):
                width = 8 if wire == 1 else 4
            else:
                raise ValueError(f"Unsupported protobuf wire type {wire}")
            value = data[offset:offset + width]
            if len(value) != width:
                raise ValueError("Truncated protobuf field")
            offset += width
        fields.setdefault(field, []).append(value)
    return fields


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def extract_ota(payload, out):
    codecs = {0: bytes, 1: bz2.decompress, 8: lzma.decompress}
    records = {}
    with payload.open("rb") as source:
        magic, version, length, sig_size = struct.unpack(">4sQQI", read_exact(source, 24))
        if (magic, version) != (b"CrAU", 2):
            raise ValueError("Expected Android OTA payload version 2")
        manifest = protobuf(read_exact(source, length))
        data_start = source.tell() + sig_size
        if manifest.get(12, [0]) != [0]:
            raise ValueError("Expected a full OTA payload")
        block = manifest.get(3, [4096])[0]
        for raw in manifest[13]:
            part = protobuf(raw)
            name = part[1][0].decode("ascii")
            if name not in DYNAMIC:
                continue
            if part.get(6):
                raise ValueError(f"{name} has a source partition")
            info = protobuf(part[7][0])
            size, expected = info[1][0], info[2][0].hex()
            path = out / f"quest_{name}.img"
            covered = []
            with path.open("xb") as target:
                target.truncate(size)
                for raw_op in part[8]:
                    op = protobuf(raw_op)
                    kind = op[1][0]
                    if op.get(4) or kind not in (*codecs, 6, 7):
                        raise ValueError(f"{name} uses unsupported operation {kind}")
                    spans = []
                    for raw_extent in op[6]:
                        extent = protobuf(raw_extent)
                        start, count = extent[1][0] * block, extent[2][0] * block
                        spans.append((start, count))
                        covered.append((start, start + count))
                    total = sum(count for _, count in spans)
                    zero_fill = kind in (6, 7)
                    if not zero_fill:
                        source.seek(data_start + op.get(2, [0])[0])
                        blob = read_exact(source, op[3][0])
                        if op.get(8, [b""])[0] != hashlib.sha256(blob).digest():
                            raise ValueError(f"{name} operation hash mismatch")
                        data = codecs[kind](blob)
                        if len(data) != total:
                            raise ValueError(f"{name} operation length mismatch")
                    offset = 0
                    for start, count in spans:
                        if start + count > size:
                            raise ValueError(f"{name} operation exceeds partition")
                        if not zero_fill:
                            target.seek(start)
                            target.write(memoryview(data)[offset:offset + count])
                        offset += count
            last = 0
            for start, end in sorted(covered):
                if start < last:
                    raise ValueError(f"{name} has overlapping OTA extents")
                last = end
            actual = sha256(path)
            if actual != expected:
                raise ValueError(f"{name} partition hash mismatch: {actual} != {expected}")
            records[name] = {"image": path.name, "bytes": size, "sha256": actual}
            print(f"Verified OTA image {name} ({size:,} bytes)", flush=True)
    if set(records) != set(DYNAMIC):
        raise ValueError("OTA does not contain every required partition")
    return records


def verify_structure(data, length, checksum_offset):
    stored = data[checksum_offset:checksum_offset + 32]
    body = data[:checksum_offset] + bytes(32) + data[checksum_offset + 32:length]
    if hashlib.sha256(body).digest() != stored:
        raise ValueError("Invalid logical partition metadata checksum")


def table(header, data, offset, row_size):
    start, count, width = struct.unpack_from("<III", header, offset)
    if width != row_size or start + count * width > len(data):
        raise ValueError("Invalid logical partition table descriptor")
    return [data[i:i + width] for i in range(start, start + count * width, width)]


def name_of(row, width=36):
    return row[:width].split(b"\0", 1)[0].decode("ascii")


def read_layout(source, slot, capacity):
    geometry = []
    for address in (4096, 8192):
        source.seek(address)
        geom = read_exact(source, 4096)
        magic, length = struct.unpack_from("<II", geom)
        if magic != 0x616C4467 or length != 52:
            raise ValueError("Invalid super partition geometry")
        verify_structure(geom, length, 8)
        geometry.append(geom[:length])
    if geometry[0] != geometry[1]:
        raise ValueError("Super partition geometry copies differ")
    maximum, slots, block = struct.unpack_from("<III", geometry[0], 40)
    if slot >= slots or block != 4096:
        raise ValueError("Invalid super partition slot or block size")
    address = 12288 + slot * maximum
    copies = []
    for base in (address, address + slots * maximum):
        source.seek(base)
        blob = read_exact(source, maximum)
        magic, major, minor, length = struct.unpack_from("<IHHI", blob)
        if magic != 0x414C5030 or major != 10 or length not in (128, 256):
            raise ValueError("Unsupported super partition metadata header")
        table_size = struct.unpack_from("<I", blob, 44)[0]
        header, data = blob[:length], blob[length:length + table_size]
        verify_structure(header, length, 12)
        if hashlib.sha256(data).digest() != header[48:80]:
            raise ValueError("Invalid super partition table checksum")
        copies.append((header, data))
    if copies[0] != copies[1]:
        raise ValueError("Super partition metadata copies differ")
    header, data = copies[0]
    partitions, extents, groups, devices = (
        table(header, data, offset, width)
        for offset, width in ((80, 52), (92, 24), (104, 48), (116, 64))
    )
    if len(devices) != 1:
        raise ValueError("Expected a single super block device")
    first, alignment, alignment_offset, size = struct.unpack_from("<QIIQ", devices[0])
    if size != capacity or name_of(devices[0][24:]) != "super":
        raise ValueError("Super block device does not match input image")
    decoded = {}
    for row in partitions:
        name = name_of(row)
        attrs, start, count, group = struct.unpack_from("<IIII", row, 36)
        if name in decoded or start + count > len(extents) or group >= len(groups):
            raise ValueError(f"Invalid logical partition {name}")
        ranges = []
        for raw in extents[start:start + count]:
            sectors, kind, base, device = struct.unpack("<QIQI", raw)
            if not sectors or kind not in (0, 1):
                raise ValueError(f"Invalid extent for {name}")
            if kind == 0 and (device != 0 or base < first or (base + sectors) * SECTOR > size):
                raise ValueError(f"Extent exceeds super device for {name}")
            ranges.append((base * SECTOR if kind == 0 else None, sectors * SECTOR))
        decoded[name] = {
            "bytes": sum(length for _, length in ranges),
            "extents": ranges,
            "attributes": attrs,
            "group": name_of(groups[group]),
        }
    return {
        "major": major, "minor": minor, "bytes": size, "first_sector": first,
        "alignment": alignment, "alignment_offset": alignment_offset,
        "groups": {name_of(row): struct.unpack_from("<Q", row, 40)[0] for row in groups},
        "partitions": decoded,
    }


def copy_extent(source, target, offset, remaining):
    if offset is not None:
        source.seek(offset)
    while remaining:
        length = min(remaining, CHUNK)
        target.write(bytes(length) if offset is None else read_exact(source, length))
        remaining -= length


def extract_super(path, out, slot):
    records = {}
    with path.open("rb") as source:
        layout = read_layout(source, slot, path.stat().st_size)
        side = "ab"[slot]
        for name in DYNAMIC:
            partition = layout["partitions"][f"{name}_{side}"]
            if not partition["bytes"]:
                raise ValueError(f"Empty {name}_{side} in slot metadata {slot}")
            image = out / f"vrx_{name}_{side}.img"
            with image.open("xb") as target:
                for offset, length in partition["extents"]:
                    copy_extent(source, target, offset, length)
            records[name] = {
                "image": image.name, "bytes": partition["bytes"], "sha256": sha256(image),
            }
            print(f"Read VRX raw {name}_{side} ({partition['bytes']:,} bytes)", flush=True)
    return records, layout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--super", type=Path, required=True)
    parser.add_argument("--slot", choices=(0, 1), type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(HERE):
        parser.error("Output must be within the project directory")
    if output.exists():
        parser.error("Specify a new output directory")
    if shutil.disk_usage(HERE).free < 16 * 1024**3:
        parser.error("Need at least 16 GiB of free working space")
    output.mkdir()
    quest = extract_ota(args.payload, output)
    vrx, layout = extract_super(args.super, output, args.slot)
    report = {
        "payload": str(args.payload.resolve()), "super": str(args.super.resolve()),
        "slot_metadata": args.slot, "quest": quest, "vrx": vrx, "layout": layout,
        "candidate": {p: (quest if p in SYSTEM else vrx)[p] for p in DYNAMIC},
        "status": "raw_inputs_verified_only",
    }
    with (output / "inputs.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
