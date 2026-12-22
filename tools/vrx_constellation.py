"""Exercise the stock LED record decoder basic blocks offline. No hardware or HAL calls."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import re
import struct

from vrx_sources import Q2, PRO, Sources, factory


@dataclass(frozen=True)
class Decoder:
    """Offsets into the first, identity-mapped PT_LOAD of one exact v74 engine."""
    sha256: str
    point: int
    advance: int
    finish: int
    size_check: int
    invalid: int
    append_end: int


DECODERS = {
    PRO: Decoder("0ff65ba90a519d0e9869fd0711b912312ac1fd0f228cc00329f221c9d778f426",
                 0x2D734, 0x207DD34, 0x207E170, 0x207DFF4, 0x207E1D4, 0x207E15C),
    Q2: Decoder("5d135f11c56733131657e1f268e7061ea54fa1bd0d2fe5830884f3c1e4ae71dc",
                0x12CE02, 0x23C9D84, 0x23CA358, 0x23CA14C, 0x23CA3AC, 0x23CA19C),
}


def reference_profiles(lib: bytes, model: str) -> dict:
    """Read the original 15-point CAD payloads. Keep identity and IMU data out of generated profiles."""
    fields = (b"Position: ", b"Normal: ", b"isVisibleThreshold (deg): ",
              b"isReliableThreshold (deg): ", b"lensingIndex: ")
    if not all(b"\t" + field + b"\0" in lib for field in fields):
        raise ValueError("Unexpected stock LED field names")
    profiles = {}
    for match in re.finditer(rb'"ModelPoints"\s*:', lib):
        start = lib.rfind(b"\0", 0, match.start()) + 1
        end = lib.index(b"\0", match.start())
        payload = lib[start:end]
        obj = json.loads(payload, object_pairs_hook=factory.unique_fields)["TrackedObject"]
        points = obj["ModelPoints"]
        if "Point0" not in points:
            continue
        if set(points) != {f"Point{i}" for i in range(15)}:
            raise ValueError("Unexpected stock CAD layout")
        side = {"1WMHCR": "Right", "1WMHCL": "Left"}[obj["SerialNumber"][:6]]
        tails = {tuple(p[6:]) for p in points.values()}
        if side in profiles or len(tails) != 1 or any(
                len(p) != 9 or not all(math.isfinite(x) for x in p)
                or abs(math.hypot(*p[3:6]) - 1.0) > 0.002 for p in points.values()):
            raise ValueError("Invalid CAD geometry")
        visible, reliable, lens = tails.pop()
        if not 0 < reliable <= visible <= 180 or f"Model{lens}" not in obj["Lensing"]:
            raise ValueError("Invalid CAD optics")
        profiles[side] = {"profile_offset": hex(start), "profile_sha256": hashlib.sha256(payload).hexdigest(),
                          "count": len(points), "visible_deg": visible, "reliable_deg": reliable,
                          "lensing_index": lens, "lensing_model_present": True}
    if set(profiles) != {"Left", "Right"}:
        raise ValueError("Incomplete CAD profiles for " + model)
    return profiles


def probe(sources: Sources, model: str, geometry: dict) -> dict:
    """Run the stock width check, append, loop bound and nonempty checks separately.

    Key lookup, text parsing, allocation, downstream matching and IMU fusion are
    outside these blocks. Scratch values are deliberately synthetic and never
    persisted as a controller calibration.
    """
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import (UC_ARM64_REG_X0, UC_ARM64_REG_X21, UC_ARM64_REG_X19,
                                     UC_ARM64_REG_SP, UC_ARM64_REG_PC, UC_ARM64_REG_X29)

    d = DECODERS[model]
    lib = sources.read(model, "system_ext", "/lib64/libtrackingengines.so")
    if hashlib.sha256(lib).hexdigest() != d.sha256 or lib[d.point:d.point+6] != b"Point\0":
        raise ValueError("Unknown decoder layout")
    profiles = reference_profiles(lib, model)
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    code = d.advance & ~4095
    cpu.mem_map(code, 8192)
    cpu.mem_write(code, lib[code:code+8192])
    stack, obj, src, dst = 0x100000, 0x101000, 0x102000, 0x103000
    cpu.mem_map(stack, 0x4000)
    cpu.reg_write(UC_ARM64_REG_SP, stack)
    cpu.reg_write(UC_ARM64_REG_X29, stack + 0x200)
    cpu.mem_write(stack + 0x28, struct.pack("<Q", obj))

    def run(address: int, count: int) -> int:
        cpu.emu_start(address, 0, count=count)
        return cpu.reg_read(UC_ARM64_REG_PC)

    def record(width: int) -> bool:
        if model == PRO:
            cpu.reg_write(UC_ARM64_REG_X0 + 23, src)
            cpu.reg_write(UC_ARM64_REG_X0 + 26, src + 4*width)
        else:
            cpu.reg_write(UC_ARM64_REG_X0 + 22, obj)
            cpu.reg_write(UC_ARM64_REG_X0 + 8, src)
            cpu.reg_write(UC_ARM64_REG_X0 + 25, src + 4*width)
        next_pc = run(d.size_check, 3)
        if next_pc == d.invalid:
            return False
        if next_pc != d.size_check + 12:
            raise ValueError("Unexpected calibration branch")
        cpu.emu_start(next_pc, d.append_end, count=40)
        if cpu.reg_read(UC_ARM64_REG_PC) != d.append_end:
            raise ValueError("Stock append did not complete")
        return True

    cpu.mem_write(obj + 0x48, struct.pack("<3Q", dst, dst, dst + 20*36))
    widths = [n for n in (6, 8, 9, 10) if record(n)]
    if widths != [9]:
        raise ValueError("Unexpected LED width")
    for idx in (13, 14, 18, 19):
        cpu.reg_write(UC_ARM64_REG_X21, idx)
        if run(d.advance, 3) != (d.finish if idx == 19 else d.advance + 12):
            raise ValueError("Unexpected Point key bound")
    nonempty = {}
    for n in (0, 14, 15):
        cpu.mem_write(obj + 0x48, struct.pack("<3Q", dst, dst, dst + 20*36))
        for idx in range(n):
            cpu.mem_write(src, struct.pack("<9f", *range(8), idx + 0.75))
            if not record(9) or cpu.mem_read(dst + 36*idx, 36) != struct.pack("<8fi", *range(8), idx):
                raise ValueError("Unexpected record conversion")
        cpu.reg_write(UC_ARM64_REG_X0 + (20 if model == PRO else 22), obj)
        run(d.finish, 3)
        nonempty[str(n)] = bool(cpu.reg_read(UC_ARM64_REG_X19))
    if nonempty != {"0": False, "14": True, "15": True}:
        raise ValueError("Unexpected final vector check")
    # Exercise record storage with actual VRX table ordering. The stock
    # thresholds are test inputs only, never exported as VRX calibration.
    storage_checks = {}
    for side, hand in geometry["hands"].items():
        cpu.mem_write(obj + 0x48, struct.pack("<3Q", dst, dst, dst + 20*36))
        reference = profiles[side]
        expected = bytearray()
        for pos, direction in zip(hand["leds_pos"], hand["leds_normal"], strict=True):
            values = [*pos, *direction, reference["visible_deg"], reference["reliable_deg"]]
            index = reference["lensing_index"]
            cpu.mem_write(src, struct.pack("<9f", *values, index))
            if not record(9):
                raise ValueError("Stock point record rejected")
            expected.extend(struct.pack("<8fi", *values, index))
        end = struct.unpack("<Q", cpu.mem_read(obj + 0x50, 8))[0]
        if end != dst + len(expected) or cpu.mem_read(dst, len(expected)) != expected:
            raise ValueError("Point order or geometry lost during stock append")
        storage_checks[side] = len(expected) // 36
    cad_comparison = {}
    if model == PRO:
        # The enabled optional stock CAD correction compares *byte lengths*
        # before it compares the individual positions and directions.
        cpu.mem_map(0x207c000, 4096)
        cpu.mem_write(0x207c000, lib[0x207c000:0x207d000])
        for n in (14, 15):
            cpu.mem_write(stack + 0x1e8, struct.pack("<QQ", dst, dst + 15*36))
            cpu.mem_write(obj + 0x48, struct.pack("<QQ", src, src + n*36))
            cpu.reg_write(UC_ARM64_REG_X19, obj)
            dest = run(0x207c15c, 10)
            if dest != (0x207c2e4 if n == 14 else 0x207c184):
                raise ValueError("Unexpected stock CAD length branch")
            cad_comparison[str(n)] = hex(dest)
    return {"record_bytes": 36, "accepted_widths_among_6_8_9_10": widths,
            "record_storage": "float32[8], int32", "key_range": "Point0..Point19",
            "nonempty_after_synthetic_appends": nonempty,
            "width_check_pc": hex(d.size_check), "loop_pc": hex(d.advance),
            "scope": "isolated decoder blocks, no key lookup or downstream solver",
            "stock_cad": profiles, "vrx_geometry_records_with_reference_optics": storage_checks,
            "optional_15_point_cad_length_branch": cad_comparison,
            "vrx_optics_verified": False, "cad_override_on_device_verified": False, "tracking_verified": False}
