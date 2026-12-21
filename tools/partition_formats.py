"""Read original OTA protobuf records and Android logical partition metadata."""

import hashlib
import struct


DYNAMIC = ("system", "system_ext", "product", "vendor", "odm")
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
    if not 0 <= slot < slots or block != 4096 or not 0 < maximum <= 4 << 20:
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
