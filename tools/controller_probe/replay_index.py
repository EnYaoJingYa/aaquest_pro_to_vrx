"""Replay the v74 controller-source hand solver from a built ODM image offline."""
import argparse
import io
import json
import math
from pathlib import Path
import struct
import sys
from zipfile import ZipFile

from unicorn import Uc, UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM
import unicorn.arm64_const as reg

ROOT = Path(__file__).resolve().parents[2]
TOUCH = 0x40
POINT = 0x200


def _external(vm, pc, size, data):
    """Provide only libc calls and uncontended locks. Execute Quest pose math."""
    a, b, n = (vm.reg_read(reg.UC_ARM64_REG_X0 + i) for i in range(3))
    if pc in (0x6a9020, 0x6a8fb0) and n > 0x10000:
        raise ValueError("Unexpected controller solver copy length")
    if pc == 0x6a9020:
        vm.mem_write(a, bytes(vm.mem_read(b, n)))
    elif pc == 0x6a8fb0:
        vm.mem_write(a, bytes([b]) * n)
    elif pc in (0x6a8f40, 0x6a93c0):
        x, y = (struct.unpack("<f", struct.pack("<I", vm.reg_read(reg.UC_ARM64_REG_S0 + i)))[0]
                for i in range(2))
        if pc == 0x6a8f40:
            vm.mem_write(a, struct.pack("<f", math.sin(x)))
            vm.mem_write(b, struct.pack("<f", math.cos(x)))
        else:
            vm.reg_write(reg.UC_ARM64_REG_S0, struct.unpack("<I", struct.pack("<f", math.atan2(x, y)))[0])
    elif pc not in (0x66f53c, 0x66f580):
        raise ValueError(f"Unexpected v74 dependency at {pc:#x}")
    vm.reg_write(reg.UC_ARM64_REG_PC, vm.reg_read(reg.UC_ARM64_REG_LR))


class ControllerHand:
    """Inputs are VrApi levels, not the differently numbered hardware masks."""
    def __init__(self, client):
        vm = self.vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        vm.mem_map(0x1000, 0x8ff000)
        table, = struct.unpack_from("<Q", client, 32)
        for i in range(struct.unpack_from("<H", client, 56)[0]):
            kind, _, offset, addr, _, size = struct.unpack_from("<IIQQQQ", client, table + 56*i)
            if kind != 1 or not size:
                continue
            if addr + size > 0x800000 or offset + size > len(client):
                raise ValueError("Unexpected v74 client segment")
            # Skip the null page, including any ELF header.
            skip = max(0, 0x1000 - addr)
            if skip < size:
                vm.mem_write(addr + skip, client[offset+skip:offset+size])
        vm.reg_write(reg.UC_ARM64_REG_TPIDR_EL0, 0x810000)
        vm.hook_add(UC_HOOK_CODE, _external, begin=0x66b000, end=0x6aa740)

    def solve(self, side, trigger, state, *, grip=0., family=1, curl=0., unrestricted=False):
        vm = self.vm
        obj, out, inp, stack = 0x800000, 0x820000, 0x830000, 0x880000

        def run(pc, *args, stop=0x890000):
            vm.reg_write(reg.UC_ARM64_REG_SP, stack)
            vm.reg_write(reg.UC_ARM64_REG_LR, 0x890000)
            for i, arg in enumerate(args):
                vm.reg_write(reg.UC_ARM64_REG_X0 + i, arg)
            vm.emu_start(pc, stop, count=450000)
            if vm.reg_read(reg.UC_ARM64_REG_PC) != stop:
                raise ValueError("v74 hand solver did not return")

        vm.mem_write(obj, bytes([side]) + bytes(0xa8ef))
        vm.mem_write(out, bytes(26 * 28))
        # Native family dispatch at 0x33ff64, then initialize both motion ranges.
        vm.mem_write(stack + 0xf8, struct.pack("<I", family))
        run(0x33ff64, stop=0x33ffac)
        run(0x474c10, obj, vm.reg_read(reg.UC_ARM64_REG_W1))
        vm.mem_write(inp, bytes(0xb8))
        vm.mem_write(inp + 0x24, struct.pack("<ffI", trigger, grip, state))
        vm.mem_write(inp + 0x4c, struct.pack("<f", curl))
        vm.reg_write(reg.UC_ARM64_REG_X20, inp)
        # Provide the locate-info pointer and pack all fields before the
        # runtime traverses the application's requested motion range.
        vm.mem_write(stack + 8, struct.pack("<Q", 0x840000))
        run(0x34000c, stop=0x340100)
        vm.mem_write(inp, bytes(vm.mem_read(stack + 0x250, 36)))
        # First sample well past the smoothing window. VrShell requests range 2.
        vm.reg_write(reg.UC_ARM64_REG_D0, struct.unpack("<Q", struct.pack("<d", 10.))[0])
        run(0x474c50, obj, out, inp, int(unrestricted))
        return tuple(struct.iter_unpack("<7f", vm.mem_read(out, 26 * 28)))


def index_angle(joints):
    """PIP bend in degrees using the OpenXR proximal, intermediate and distal joints."""
    a, b, c = (joints[i][4:] for i in (7, 8, 9))
    u = tuple(y - x for x, y in zip(a, b))
    v = tuple(y - x for x, y in zip(b, c))
    cos = sum(x*y for x, y in zip(u, v)) / (math.hypot(*u) * math.hypot(*v))
    if not math.isfinite(cos):
        raise ValueError("Invalid index joint positions")
    return math.degrees(math.acos(max(-1., min(1., cos))))


def replay(stock, client):
    reference = ControllerHand(stock)
    candidate = ControllerHand(client)
    report = []
    for side in (0, 1):
        for state in (POINT, 0, TOUCH):
            for level in (0., .2, .5, 1.):
                previous = reference.solve(side, level, state)
                current = candidate.solve(side, level, state)
                expected = reference.solve(side, level, TOUCH) if level else previous
                if current != expected:
                    raise ValueError(f"Joint mismatch on side={side} state={state} travel={level}")
                report.append({"side": side, "state": hex(state), "travel": level,
                               "stock_pip_deg": round(index_angle(previous), 2),
                               "candidate_pip_deg": round(index_angle(current), 2)})
    return {"runtime_validated": False, "controller_source_replay": report}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("odm", type=Path)
    args = parser.parse_args()
    sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "toolchain/local/python-ext4")]
    from ext4 import Volume
    from verify_controller_alignment import client_from_image, installed_frames
    path = ROOT / "inputs/quest_pro_v74/filesystem/odm/apex/com.meta.xr.apex"
    with ZipFile(path) as archive:
        volume = Volume(io.BufferedReader(io.BytesIO(archive.read("apex_payload.img"))))
    with ZipFile(io.BytesIO(volume.inode_at("/priv-app/VrDriver/VrDriver.apk").open().read())) as app:
        original = app.read("lib/arm64-v8a/libvrapiimpl.so")
    assembled = client_from_image(args.odm)
    installed_frames(assembled)
    print(json.dumps(replay(original, assembled), indent=2))
