"""Read the optical model produced by S1154. The APK is never installed or copied."""
from __future__ import annotations

import hashlib
import io
import math
import struct
import zipfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn import arm64_const as cpu

from vrx_sources import BOARD, Sources

SERVER = "/app/ScHandShankService/ScHandShankService.apk"
MEMBER = "lib/arm64-v8a/libsctrl.so"
DIGEST = "6c728c3882ada707a2d521a6dd51d1f37b995538278ecdf0b7bac1a77f542e8c"


def reference_ring(sources: Sources, geometry: dict) -> tuple[dict, dict]:
    """Execute the original YAML triplet conversions, ring plane and normal adjustment."""
    with zipfile.ZipFile(io.BytesIO(sources.read(BOARD, "vendor", SERVER))) as apk:
        code = apk.read(MEMBER)
    if hashlib.sha256(code).hexdigest() != DIGEST:
        raise ValueError("Review S1154 optical model entry points")
    uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    uc.mem_map(0, 0x28e000)
    uc.mem_write(0, code[:0x28d000])
    obj, slot, xyz, normals, stack = 0x301000, 0x302000, 0x303000, 0x304000, 0x305000
    uc.mem_map(0x300000, 0x6000)
    length = 14 * 12

    def run(entry, stop):
        uc.emu_start(entry, stop, count=3000)
        if uc.reg_read(cpu.UC_ARM64_REG_PC) != stop:
            raise ValueError(f"Unexpected S1154 ring path at {entry:#x}")

    def triples(addr):
        return list(struct.iter_unpack("<3f", uc.mem_read(addr, length)))

    uc.reg_write(cpu.UC_ARM64_REG_SP, stack)
    run(0x132944, 0x132958)  # actual XY basis used by both loops
    uc.reg_write(cpu.UC_ARM64_REG_X22, slot)
    uc.mem_write(slot, struct.pack("<Q", obj))
    result = {}
    report = {"server_sha256": DIGEST, "hands": {}}
    for name, hand in geometry["hands"].items():
        # Capture arguments just before push_led_pos / push_led_normal.
        for field, dest, start, stop, offset in (
                ("leds_pos", xyz, 0x132abc, 0x132ae4, 0x60),
                ("leds_normal", normals, 0x132b64, 0x132bac, 0x48)):
            buf = slot + 0x200
            raw = b"".join(struct.pack("<3f", *v) for v in hand[field])
            if len(raw) != length:
                raise ValueError("Unexpected S1154 LED array width")
            uc.mem_write(buf, raw)
            for i in range(14):
                uc.reg_write(cpu.UC_ARM64_REG_X8, buf)
                uc.reg_write(cpu.UC_ARM64_REG_X23, 12*i)
                uc.reg_write(cpu.UC_ARM64_REG_X25, 3*i)
                run(start, stop)
                uc.mem_write(dest + 12*i, bytes(uc.mem_read(stack + offset, 12)))
        uc.mem_write(obj + 0x150, struct.pack("<6Q", xyz, xyz+length, xyz+length,
                                              normals, normals+length, normals+length))
        old = triples(normals)
        for step in (0x166084, 0x1661b0):
            uc.reg_write(cpu.UC_ARM64_REG_LR, slot)
            uc.reg_write(cpu.UC_ARM64_REG_X0, obj)
            run(step, slot)
        axis = struct.unpack("<3f", uc.mem_read(obj + 4, 12))
        new = triples(normals)
        angles = [math.degrees(math.acos(sum(x*y for x, y in zip(a, b))/(math.hypot(*a)*math.hypot(*b))))
                  for a, b in zip(old, new)]
        if axis[1] <= 0 or not all(abs(a - 10) < 0.001 for a in angles):
            raise ValueError("Unexpected S1154 emitter direction correction")
        result[name] = {"leds_pos": triples(xyz), "leds_normal": new}
        report["hands"][name] = {"ring_axis": axis, "emitter_rotation_deg": [min(angles), max(angles)]}
    return result, report
