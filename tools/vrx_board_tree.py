"""Resolve the S1154 Nordic wiring from pinned boot v2 trees and DTBO fixups."""

from __future__ import annotations

import re
from struct import unpack_from

from vrx_sources import BOARD, Sources


def tree(blob: bytes) -> dict:
    """Read FDT properties by absolute path, retaining cell byte order."""
    magic, size, pos, strings, _, _, _, _, names, length = unpack_from(">10I", blob)
    end = pos + length
    if magic != 0xd00dfeed or size != len(blob) or max(end, strings + names) > size:
        raise ValueError("Invalid S1154 device tree header")
    nodes, path = {}, []
    while pos + 4 <= end:
        token, = unpack_from(">I", blob, pos)
        pos += 4
        if token == 1:
            stop = blob.index(0, pos, end)
            path.append(blob[pos:stop].decode("ascii"))
            key = "/".join(path)
            if key in nodes:
                raise ValueError("Repeated node " + key)
            nodes[key] = {}
            pos = (stop + 4) & ~3
        elif token == 2 and path:
            path.pop()
        elif token == 3 and path:
            count, name = unpack_from(">II", blob, pos)
            pos += 8
            if pos + count > end or name >= names:
                raise ValueError("FDT property outside block")
            start = strings + name
            key = blob[start:blob.index(0, start, strings + names)].decode("ascii")
            props = nodes["/".join(path)]
            if key in props:
                raise ValueError("Repeated property " + key)
            props[key] = blob[pos:pos+count]
            pos = (pos + count + 3) & ~3
        elif token == 4:
            continue
        elif token == 9 and not path and "" in nodes:
            return nodes
        else:
            raise ValueError("Unexpected FDT structure")
    raise ValueError("Missing FDT end token")


def base_trees(sources: Sources):
    with sources.source(BOARD + "/partitions/boot_b.img").open("rb") as stream:
        header = stream.read(4096)
        if header[:8] != b"ANDROID!" or unpack_from("<2I", header, 36) != (4096, 2):
            raise ValueError("Expected S1154 boot v2")
        start = 4096
        for field in (8, 16, 24, 1632):
            start += (unpack_from("<I", header, field)[0] + 4095) & ~4095
        stream.seek(start)
        remaining, = unpack_from("<I", header, 1648)
        while remaining:
            head = stream.read(8)
            size, = unpack_from(">I", head, 4)
            if not 40 <= size <= remaining:
                raise ValueError("Invalid appended DTB")
            nodes = tree(head + stream.read(size - 8))
            # S1154 appends an RTIC metadata record, not another SoC tree.
            if len(nodes) != 1 or "qcom,rtic-id" not in nodes[""]:
                yield nodes
            remaining -= size


def receiver_wiring(sources: Sources) -> dict:
    """Enumerate possible wirings without guessing which overlay the bootloader selected."""
    bases = list(base_trees(sources))
    table = sources.source(BOARD + "/partitions/dtbo_b.img").read_bytes()
    magic, size, header, stride, count, offset, _, version = unpack_from(">8I", table)
    if ((magic, header, stride, version) != (0xd7b7ab1e, 32, 32, 0)
            or not header <= offset <= offset + stride * count <= size <= len(table)):
        raise ValueError("Unexpected DTBO table")
    candidates = []
    for index in range(count):
        length, start = unpack_from(">II", table, offset + stride * index)
        if start < offset + stride * count or start + length > size:
            raise ValueError("Invalid overlay bounds")
        overlay = tree(table[start:start+length])
        for path, device in overlay.items():
            if b"nordic,spicontroller" not in device.get("compatible", b"").split(b"\0"):
                continue
            parent = path.rsplit("/", 1)[0]
            fragment = parent.removesuffix("/__overlay__")
            if overlay[parent]["status"] not in (b"ok\0", b"okay\0"):
                continue
            target = (fragment + ":target:0").encode("ascii")
            symbol, = [name for name, refs in overlay["/__fixups__"].items() if target in refs.split(b"\0")]
            bus, = {base["/__symbols__"][symbol].rstrip(b"\0").decode("ascii") for base in bases}
            if any(base[bus]["compatible"] != b"qcom,spi-geni\0" for base in bases):
                raise ValueError("Receiver target is not a GENI SPI bus")
            candidates.append({
                "index": index, "model": overlay[""]["model"].rstrip(b"\0").decode("ascii"),
                "board_id": list(unpack_from(">II", overlay[""]["qcom,board-id"])),
                "symbol": symbol, "spi": bus, "chip_select": unpack_from(">I", device["reg"])[0],
                "max_hz": unpack_from(">I", device["spi-max-frequency"])[0],
                "irq_gpio": unpack_from(">I", device["nordic,irq-gpio"], 4)[0],
            })
    if not candidates:
        raise ValueError("No S1154 Nordic wiring")
    return {"base_count": len(bases), "overlay_count": count, "candidates": candidates}


def command_wiring(sources: Sources, command: bytes) -> dict:
    """Bind the only supported factory transport to its actual DTBO candidate."""
    paths = re.findall(rb"/sys/devices/platform/soc/[0-9a-f]+\.spi/spi_master/spi\d+/spi\d+\.\d+/js(?:mem|request)\0",
                       command)
    names = {p.decode("ascii").rstrip("\0").rsplit("/", 1)[1] for p in paths}
    if names != {"jsmem", "jsrequest"} or len(paths) != 2:
        raise ValueError("Review Nordic control and shared-memory paths")
    parent, = {p.decode("ascii").rsplit("/", 1)[0] for p in paths}
    match = re.fullmatch(r"/sys/devices/platform/soc/([0-9a-f]+)\.spi/spi_master/spi(\d+)/spi\2\.(\d+)", parent)
    if not match:
        raise ValueError("Review S1154 SPI master and chip select")
    spi = "/soc/spi@" + match[1]
    chip = int(match[3])
    selected, = [row for row in receiver_wiring(sources)["candidates"]
                 if row["spi"] == spi and row["chip_select"] == chip]
    table = sources.source(BOARD + "/partitions/dtbo_b.img").read_bytes()
    stride, _, offset = unpack_from(">III", table, 12)
    length, start = unpack_from(">II", table, offset + selected["index"] * stride)
    nodes = tree(table[start:start+length])
    child, = [path for path, values in nodes.items()
              if values.get("compatible") == b"nordic,spicontroller\0"]
    if child.rsplit("/", 1)[1] != f"nordic@{chip:x}":
        raise ValueError("Unexpected Nordic DT child")
    irq = nodes[child]["nordic,irq-gpio"]
    if len(irq) != 12:
        raise ValueError("Unexpected Nordic IRQ cell count")
    return {"directory": parent, "node": spi + "/" + child.rsplit("/", 1)[1],
            "overlay": selected["index"], "chip_select": chip, "max_hz": selected["max_hz"],
            "irq_gpio": selected["irq_gpio"], "irq_flags": unpack_from(">I", irq, 8)[0]}


def wiring_header(row: dict) -> str:
    return f"""#pragma once
namespace vrx::radio {{
inline constexpr char device[] = "{row['directory']}";
inline constexpr char node[] = "{row['node']}";
inline constexpr unsigned chip = {row['chip_select']};
inline constexpr unsigned max_hz = {row['max_hz']};
inline constexpr unsigned irq = {row['irq_gpio']};
inline constexpr unsigned flags = {row['irq_flags']};
}}
"""
