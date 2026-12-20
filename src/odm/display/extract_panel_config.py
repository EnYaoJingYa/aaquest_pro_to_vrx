"""Decode the S1154 dual DSI panel from the two pinned Android overlay tables."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import unpack_from

PINS = {
    "a": "0efeaf79cd1313740384d0466f88fcaeb7bd11b8c55666af7844845c230e2aa2",
    "b": "0226a07fac2df5cbe0abf96557499de42f8f856d27b731989ebd1dfb27056c86",
}
PANEL = "qcom,mdss_dsi_tcl_2280p_90fps_dsc_video"
NAME = b"Tcl 2280p 90fps video mode dsc dsi panel\0"
FIELDS = ("panel-width", "panel-height", "panel-framerate", "v-pulse-width",
          "v-back-porch", "v-front-porch", "h-pulse-width", "h-back-porch", "h-front-porch")


def check(ok, message):
    if not ok:
        raise ValueError(message)


def section(data, start, size):
    check(0 <= start <= len(data) and 0 <= size <= len(data) - start, "DT section out of bounds")
    return data[start:start + size]


def tree(blob):
    magic, length, start, strings, _, version, _, _, ns, nt = unpack_from(">10I", section(blob, 0, 40))
    check(magic == 0xD00DFEED and length == len(blob) and version == 17, "Invalid FDT header")
    check(start >= 40 and start % 4 == 0 and strings >= start + nt, "Invalid FDT layout")
    names = section(blob, strings, ns)
    data = section(blob, start, nt)
    stack, nodes, pos = [], {}, 0
    while pos < len(data):
        op, = unpack_from(">I", section(data, pos, 4))
        pos += 4
        if op == 1:
            end = data.index(0, pos)
            name = data[pos:end].decode("ascii")
            check("/" not in name and (bool(name) if stack else not name), "Invalid node name")
            stack.append(name)
            key = tuple(stack)
            check(key not in nodes, "Duplicate FDT node")
            nodes[key] = {}
            pos = (end + 4) & ~3
        elif op == 2:
            check(stack, "Unbalanced FDT")
            stack.pop()
        elif op == 3:
            check(stack, "Property outside FDT node")
            size, index = unpack_from(">II", section(data, pos, 8))
            pos += 8
            name = names[index:names.index(0, index)].decode("ascii")
            props = nodes[tuple(stack)]
            check(name and name not in props, "Invalid or duplicate FDT property")
            props[name] = section(data, pos, size)
            pos = (pos + size + 3) & ~3
        elif op == 9:
            check(not stack and pos == nt, "Malformed FDT end")
            return nodes
        elif op != 4:
            raise ValueError("Unknown FDT token")
    raise ValueError("Missing FDT end")


def read_table(data):
    magic, size, header, stride, count, offset, _, version = unpack_from(">8I", section(data, 0, 32))
    check((magic, header, stride, version) == (0xD7B7AB1E, 32, 32, 0), "Invalid DTBO header")
    cursor = offset + count * stride
    check(count and header <= offset and cursor <= size <= len(data), "Invalid DTBO entries")
    values = set()
    for i in range(count):
        length, start = unpack_from(">II", data, offset + i * stride)
        check(cursor <= start and start + length <= size, "Overlapping or invalid overlay")
        cursor = start + length
        nodes = tree(section(data, start, length))
        found = 0
        for key, props in nodes.items():
            if len(key) != 4 or key[2:] != ("__overlay__", PANEL):
                continue
            check(props.get("qcom,mdss-dsi-panel-name") == NAME, "Wrong TCL panel")
            modes = key + ("qcom,mdss-dsi-display-timings",)
            for path, timing in nodes.items():
                if path[:-1] != modes or not path[-1].startswith("timing@"):
                    continue
                cells = [timing.get("qcom,mdss-dsi-" + field, b"") for field in FIELDS]
                check(all(len(cell) == 4 for cell in cells), "Missing or invalid timing cell")
                values.add(tuple(int.from_bytes(cell, "big") for cell in cells))
                found += 1
        check(found, f"Missing TCL timing in overlay {i}")
    check(len(values) == 1, "Conflicting TCL timings")
    mode = values.pop()
    check(mode[:3] == (2280, 2280, 90) and all(0 < n < 512 for n in mode[3:]), "Unsupported panel")
    return mode, count


@dataclass(frozen=True)
class Panel:
    cells: tuple
    entries: int

    def report(self):
        half, height, hz, pulse, back, front, hp, hb, hf = self.cells
        return dict(panel=PANEL, dtbo_sha256=dict(PINS), overlays_per_slot=self.entries,
                    vrx_mode=[2 * half, height, hz], vertical_lines=[pulse + back, height,
                    pulse + back + height + front], horizontal_total=2 * (half + hp + hb + hf),
                    timing_cells=dict(zip(FIELDS, self.cells)), phase_verified=False)

    def header(self):
        data = self.report()
        width, height, hz = data["vrx_mode"]
        first, _, total = data["vertical_lines"]
        period = round(1_000_000_000 / hz)
        values = dict(WIDTH=width, HEIGHT=height, HZ=hz, FIRST=first, TOTAL=total,
                      PERIOD=period, TOLERANCE=period // 50)
        return "".join(f"#define VRX_{key} {value}\n" for key, value in values.items())


def load_panel(a: Path, b: Path):
    tables = []
    for slot, path in (("b", b), ("a", a)):
        check(path.stat().st_size == 25_165_824, f"Wrong dtbo_{slot} length")
        raw = path.read_bytes()
        check(sha256(raw).hexdigest() == PINS[slot], f"Unexpected S1154 dtbo_{slot}")
        tables.append(read_table(raw))
    check(tables[0] == tables[1], "A/B panel mismatch")
    return Panel(*tables[0])
