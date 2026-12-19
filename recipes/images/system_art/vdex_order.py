"""Stabilize ART 027 verifier-dependency numbering after a two-worker build."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from struct import pack_into, unpack_from
from zipfile import ZipFile


def check(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def word(data: bytes, at: int) -> int:
    check(0 <= at <= len(data) - 4, "Truncated 32-bit field")
    return unpack_from("<I", data, at)[0]


def encode(value: int) -> bytes:
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def pairs(data: bytes) -> list[tuple[int, int]]:
    """Decode the sorted set of assignability checks for one DEX class."""
    values = []
    value = shift = 0
    for byte in data:
        value |= (byte & 127) << shift
        if byte & 128:
            shift += 7
            check(shift < 35, "Invalid verifier index")
        else:
            check(value <= 0xffffffff, "Verifier index overflow")
            values.append(value)
            value = shift = 0
    check(not shift and len(values) % 2 == 0, "Partial verifier dependency")
    result = list(zip(values[::2], values[1::2], strict=True))
    check(result == sorted(set(result)), "Unordered verifier dependencies")
    return result


@dataclass
class Table:
    start: int
    end: int
    ids: int
    strings: list[bytes]
    records: list[tuple[int, int, int, list[tuple[int, int]]]]

    def meaning(self) -> tuple:
        """Resolve every extra string ID so numeric allocation order is immaterial."""
        def resolve(index: int) -> int | bytes:
            return index if index < self.ids else self.strings[index - self.ids]

        return (sorted(self.strings), [
            (cls, frozenset((resolve(a), resolve(b)) for a, b in deps))
            for cls, _, _, deps in self.records
        ])


def read_table(data: bytes, start: int, end: int, ids: int, classes: int) -> Table:
    """All offsets are relative to the beginning of the verifier section."""
    stop = start + classes * 4
    limit = word(data, stop)
    table = (limit + 3) & ~3
    check(stop + 4 <= limit <= table <= end - 4, "Invalid verifier table boundary")
    count = word(data, table)
    cursor = table + 4 + count * 4
    check(cursor <= end, "Invalid verifier string count")
    names = []
    for i in range(count):
        check(word(data, table + 4 * (i + 1)) == cursor, "Non-contiguous verifier strings")
        zero = data.index(b"\0", cursor, end)
        names.append(data[cursor:zero])
        cursor = zero + 1
    check(len(set(names)) == count and end - cursor < 4 and not any(data[cursor:end]),
          "Unexpected verifier string layout")
    records = []
    current = limit
    for cls in reversed(range(classes)):
        offset = word(data, start + cls * 4)
        if offset != 0xffffffff:
            check(stop + 4 <= offset <= current, "Invalid class dependency offset")
            deps = pairs(data[offset:current])
            check(all(max(pair) < ids + count for pair in deps), "Unknown verifier string ID")
            records.append((cls, offset, current, deps))
            current = offset
    check(current == stop + 4, "Gap before class dependencies")
    return Table(table, cursor, ids, names, records[::-1])


def order_for(table: Table, primary: bool) -> list[int]:
    """Use first referencing DEX class, retaining local ties within one class."""
    first = {}
    for cls, _, _, deps in table.records:
        for pair in deps:
            for index in pair:
                if index >= table.ids:
                    first.setdefault(index - table.ids, cls)
    if primary:
        # services/classes.dex has two adjacent worker discoveries in the
        # V149 numbering. Both names must already exist in the compiler output.
        context = table.strings.index(b"Landroid/content/ContextWrapper;")
        fmt = table.strings.index(b"Ljava/text/Format;")
        check((first[context], first[fmt]) == (1442, 1435), "Changed services DEX classes")
        first[context], first[fmt] = first[fmt], first[context]
        # ART interns this descriptor even though no emitted pair uses it.
        unused = table.strings.index(b"Landroid/net/PlatformVpnProfile;")
        check(unused not in first, "Unexpected VPN profile dependency")
    else:
        unused = None
    result = sorted(first, key=lambda i: (first[i], i))
    if unused is not None:
        result.insert(17, unused)
    check(sorted(result) == list(range(len(table.strings))), "Unaccounted verifier descriptor")
    return result


def reorder(data: bytearray, table: Table, order: list[int]) -> None:
    """Renumber strings and all references without changing any class boundary."""
    check(sorted(order) == list(range(len(table.strings))), "Invalid descriptor permutation")
    remap = {table.ids + old: table.ids + new for new, old in enumerate(order)}
    cursor = table.start + 4 * (len(order) + 1)
    for new, old in enumerate(order):
        pack_into("<I", data, table.start + 4 * (new + 1), cursor)
        value = table.strings[old] + b"\0"
        data[cursor:cursor + len(value)] = value
        cursor += len(value)
    check(cursor == table.end, "Changed descriptor table length")
    for _, start, end, deps in table.records:
        updated = sorted((remap.get(a, a), remap.get(b, b)) for a, b in deps)
        encoded = b"".join(encode(a) + encode(b) for a, b in updated)
        check(len(encoded) == end - start, "Changed class dependency length")
        data[start:end] = encoded


def stabilize(vdex: bytes, jar: bytes, name: str) -> tuple[bytes, list[list[int]]]:
    """Only rewrite the fresh compiler's verifier section. Keep all DEX checksums."""
    check(vdex[:8] == b"vdex027\0" and word(vdex, 8) == 4, "Expected VDEX 027")
    check([word(vdex, n) for n in (12, 24, 36, 48)] == [0, 1, 2, 3], "Unexpected VDEX sections")
    start = word(vdex, 40)
    end = start + word(vdex, 44)
    check(60 <= start < end <= word(vdex, 52) <= len(vdex), "Invalid verifier section")
    data = bytearray(vdex[start:end])
    orders = []
    with ZipFile(BytesIO(jar)) as archive:
        count = word(vdex, 20) // 4
        check(count == (2 if name == "services" else 1) and word(data, 0) == count * 4,
              "Unexpected DEX file count")
        offsets = [word(data, 4 * i) for i in range(count)] + [len(data)]
        for i in range(count):
            info = archive.getinfo("classes.dex" if i == 0 else f"classes{i + 1}.dex")
            check(info.CRC == word(vdex, word(vdex, 16) + 4 * i), "DEX checksum mismatch")
            with archive.open(info) as stream:
                header = stream.read(112)
            args = (offsets[i], offsets[i + 1], word(header, 56), word(header, 96))
            table = read_table(bytes(data), *args)
            order = order_for(table, name == "services" and i == 0)
            reorder(data, table, order)
            check(read_table(bytes(data), *args).meaning() == table.meaning(),
                  "Verifier dependency semantics changed")
            orders.append(order)
    return vdex[:start] + bytes(data) + vdex[end:], orders
