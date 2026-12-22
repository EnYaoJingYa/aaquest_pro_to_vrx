"""Execute the pinned v74 wrapper's missing-service branches without calling Binder."""
from __future__ import annotations

import struct

from vrx_abi import bits
from vrx_sources import PRO, Q2

# Entry addresses in the shared Pro / Quest 2 v74 wrapper. The two direct
# constructors use a different ABI from the unique_ptr factory returns.
FACTORIES = {
    "ICameraProvider": 0x55298, "IControllerStateProvider": 0x8e3e8,
    "IExternalTimingProvider": 0x99068, "IMotionSensorProvider": 0xaac3c,
    "IImu": 0xaae4c, "IMag": 0xab6e0, "IIad": 0xab8f0, "IZapper": 0xb5370,
}
CONSTRUCTORS = {"IControllerProvider": 0x68730, "IFaceEyeTrackingLed": 0x9bb84}


def imports(data: bytes):
    """Resolve the names behind actual AArch64 PLT jumps from dynamic relocations."""
    if bits(data) != 64:
        raise ValueError("Expected a v74 ARM64 wrapper")
    offset, = struct.unpack_from("<Q", data, 40)
    size, count, _ = struct.unpack_from("<HHH", data, 58)
    if size != 64 or offset + count*size > len(data):
        raise ValueError("Invalid v74 section table")
    sections = list(struct.iter_unpack("<II4QIIQQ", data[offset:offset+count*size]))
    for section in sections:
        if section[1] != 4:  # SHT_RELA
            continue
        symbols = sections[section[6]]
        strings = sections[symbols[6]]
        pos, length = section[4:6]
        for slot, info, _ in struct.iter_unpack("<QQq", data[pos:pos+length]):
            if info & 0xffffffff != 1026:  # R_AARCH64_JUMP_SLOT
                continue
            index = info >> 32
            if symbols[1] != 11 or symbols[9] != 24 or index * 24 >= symbols[5]:
                raise ValueError("Invalid v74 import")
            name, = struct.unpack_from("<I", data, symbols[4]+24*index)
            start = strings[4]+name
            yield slot, data[start:data.index(b"\0", start, strings[4]+strings[5])].decode("ascii")


def called_import(binary: bytes, slots: dict, address: int) -> str:
    call, = struct.unpack_from("<I", binary, address)
    # Both pinned images have forward calls and an identity file offset for .text and .plt.
    if call >> 25 != 0x4a:
        raise ValueError("Unexpected tracker call at " + hex(address))
    plt = address + 4*(call & 0x3ffffff)
    page, load, _, jump = struct.unpack_from("<4I", binary, plt)
    if page & 0x9f00001f != 0x90000010 or load & 0xffc003ff != 0xf9400211 or jump != 0xd61f0220:
        raise ValueError("Unexpected tracker PLT sequence")
    delta = ((page >> 29) & 3) | ((page >> 3) & 0x1ffffc)
    slot = (plt & ~4095) + delta * 4096 + ((load >> 10) & 4095)*8
    return slots[slot]


def tracker_path(image: bytes, start: int, end: int, target: int, blocked: set[int]) -> bool:
    """Conservative intra-function reachability for these two Pro v74 call paths."""
    pending, seen = [start], set()
    while pending:
        pc = pending.pop()
        if pc in blocked or pc in seen or not start <= pc < end:
            continue
        if pc == target:
            return True
        seen.add(pc)
        op, = struct.unpack_from("<I", image, pc)
        if op & 0xfffffc1f == 0xd65f0000:  # RET
            continue
        if op & 0xfffffc1f == 0xd61f0000:
            raise ValueError("Unresolved indirect branch in stock tracking path")
        # Treat normal BL and BLR calls as returning. Follow both sides of
        # every conditional branch; no assumptions about machine properties.
        if op & 0xfc000000 == 0x14000000:
            field, width = op, 26
        else:
            pending.append(pc + 4)
            if op & 0xff000010 == 0x54000000 or op & 0x7e000000 == 0x34000000:
                field, width = op >> 5, 19
            elif op & 0x7e000000 == 0x36000000:
                field, width = op >> 5, 14
            else:
                continue
        sign = 1 << (width - 1)
        delta = (field & (sign - 1)) - (field & sign)
        pending.append(pc + 4*delta)
    return False


def pro_face_path(sources) -> dict:
    """Explain why the Pro face constructor cannot just be left without a provider."""
    binary = sources.read(PRO, "system_ext", "/bin/trackingservice")
    if (struct.unpack_from("<I", binary, 0x74278)[0] != 0x94000000 + (0xd55a8-0x74278)//4
            or not binary.startswith(b"FaceTrackingGlue\0", 0x475f5)):
        raise ValueError("Unexpected face construction entry")
    # Exclude only the checked std::terminate and android assertion calls.
    slots = dict(imports(binary))
    fatal = {0xd64a4: "_ZSt9terminatev", 0xd64d8: "__android_log_buf_assert", 0xd64f8: "__android_log_buf_assert"}
    for pc, name in fatal.items():
        if called_import(binary, slots, pc) != name:
            raise ValueError("Unexpected failure branch in the face constructor")
    proof = []
    for start, end, call, normal_return in ((0x7002c, 0x772b8, 0x74278, 0x772b4),
                                              (0xd55a8, 0xd6570, 0xd5c14, 0xd6434)):
        if (not tracker_path(binary, start, end, normal_return, set(fatal))
                or tracker_path(binary, start, end, normal_return, set(fatal) | {call})):
            raise ValueError("Re-evaluate Pro face service selection")
        proof.append({"from": hex(start), "to_return": hex(normal_return), "required_call": hex(call)})
    return {"source": PRO, "normal_paths": proof, "device_execution_verified": False}


def tracking_calls(sources, model) -> dict:
    """Resolve BL -> PLT -> GOT slot -> imported name in the original tracker."""
    binary = sources.read(model, "system_ext", "/bin/trackingservice")
    slots = dict(imports(binary))
    sites = {
        PRO: (0x7002c, 0x70038, 0x71eb4, 0x71ebc, 0xd5c14),
        Q2: (0x6bb90, 0x6bb9c, 0x6d2c8, 0x6d2d0),
    }
    expected = ["createImuSensor", "createMagSensor", "ControllerProviderC1", "createIadSensor"]
    eye = "FaceEyeTrackingLedC1"
    if model == PRO:
        expected.append(eye)
    elif any(eye in name for name in slots.values()):
        raise ValueError("Reassess Quest 2 eye LED construction")
    result = {}
    for address, method in zip(sites[model], expected, strict=True):
        if not called_import(binary, slots, address).endswith(method + "Ev"):
            raise ValueError("Tracker import changed: " + method)
        result[method] = hex(address)
    return result


def missing_service(sources) -> dict:
    """Inject only a null getService result. Stop at return or std::terminate."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
    from unicorn.arm64_const import (UC_ARM64_REG_X0, UC_ARM64_REG_X8, UC_ARM64_REG_LR,
                                     UC_ARM64_REG_SP, UC_ARM64_REG_TPIDR_EL0, UC_ARM64_REG_PC)

    path = "/lib64/libvrsensors-hidlwrapper.so"
    data = sources.read(PRO, "system_ext", path)
    if data != sources.read(Q2, "system_ext", path):
        raise ValueError("Separate the Q2 and Pro sensor probes")
    base, scratch, boundary = 0x100000, 0x200000, 0x300000
    result = {}
    for api, entry in {**FACTORIES, **CONSTRUCTORS}.items():
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.mem_map(base, 0x210000)
        cpu.mem_write(base, data)
        symbols = {}
        for index, (address, name) in enumerate(imports(data)):
            target = boundary+4*(index+1)
            symbols[target] = name
            cpu.mem_write(base+address, struct.pack("<Q", target))
        # Give the log path a private cell in place of the C runtime stderr pointer.
        cpu.mem_write(base+0xbbc90, struct.pack("<Q", scratch+0x800))
        cpu.mem_write(scratch, b"\xff"*8)
        cpu.reg_write(UC_ARM64_REG_X0, scratch)
        cpu.reg_write(UC_ARM64_REG_X8, scratch)
        cpu.reg_write(UC_ARM64_REG_SP, scratch+0xf000)
        cpu.reg_write(UC_ARM64_REG_TPIDR_EL0, scratch+0x1000)
        cpu.reg_write(UC_ARM64_REG_LR, boundary)
        current = base+entry
        lookup = None
        # Stop at the first external instruction. No imported code executes.
        cpu.hook_add(UC_HOOK_CODE, lambda vm, *_: vm.emu_stop(), begin=boundary, end=boundary+0xffff)
        for _ in range(6):
            cpu.emu_start(current, boundary, count=200)
            pc = cpu.reg_read(UC_ARM64_REG_PC)
            current = cpu.reg_read(UC_ARM64_REG_LR)
            if pc == boundary:
                if api in CONSTRUCTORS or cpu.mem_read(scratch, 8) != bytes(8):
                    raise ValueError("Unexpected null result for " + api)
                outcome = "null_factory_result"
                break
            name = symbols[pc]
            if api + "10getService" in name and lookup is None:
                arg = cpu.reg_read(UC_ARM64_REG_X0)
                if cpu.mem_read(arg, 9) != b"\x0edefault\0":
                    raise ValueError("Unexpected service instance")
                lookup = current-base-4
                cpu.mem_write(cpu.reg_read(UC_ARM64_REG_X8), bytes(8))
            elif name == "_ZSt9terminatev":
                outcome = "terminate"
                break
            elif name not in ("fprintf", "__android_log_write"):
                raise ValueError("Unhandled sensor import " + name)
        else:
            raise ValueError("Missing sensor outcome for " + api)
        if lookup is None:
            raise ValueError("No default service lookup for " + api)
        result[api] = {"entry": hex(entry), "lookup": hex(lookup), "on_null": outcome}
    return {"branches": result, "pro_face_path": pro_face_path(sources),
            "tracking_calls": {model: tracking_calls(sources, model) for model in (Q2, PRO)},
            "scope": "selected wrapper entries after null lookup, not caller reachability",
            "registered_on_device": False}
