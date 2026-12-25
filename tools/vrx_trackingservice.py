"""Adapt the selected Quest 2 tracker to VRX's absent optional sensor hardware."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import struct
import subprocess
import tempfile

import stage_android_sdk as ndk
import vrx_trackingservice_mag as magnetometer
from vrx_ext4 import attrs
from vrx_sources import Q2, ROOT


TRACKER = magnetometer.TRACKER
ORIGINAL_SHA = magnetometer.ORIGINAL_SHA
MAGNETOMETER_SHA = magnetometer.PATCHED_SHA
PATCHED_SHA = "d88483aea705afe549ecaa53d3eb3478db31f694d466f99457ff41467ece50f4"

ZAP_SITE = 0xF19C0
ZAP_CAVE = 0x145C60
SPAWN = 0xF19C8
UNLOCK_AND_RETURN = 0xF1A24
RX_END = 0x146000
ORIGINAL_ZAP_SITE = "a80240f9080300b5"
SOURCE = ROOT / "src/hardware/vrx_trackingservice_zap.S"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _assemble(entry: int) -> bytes:
    tools = ndk.SDK / ndk.LLVM / "bin"
    with tempfile.TemporaryDirectory(prefix=".vrx-zap-", dir=ROOT / "out") as temporary:
        work = Path(temporary)
        environment = dict(os.environ, TMP=str(work), TEMP=str(work))

        def run(*arguments: object) -> None:
            subprocess.run([str(argument) for argument in arguments], cwd=work, env=environment,
                           timeout=120, check=True)

        run(tools / "clang.exe", "--target=aarch64-linux-android32", "-c",
            SOURCE, "-o", "zap.o")
        run(tools / "ld.lld.exe", f"--Ttext={entry:#x}",
            "--entry=vrx_trackingservice_zap_start", "--no-relax",
            f"--defsym=spawn={SPAWN:#x}",
            f"--defsym=unlock_and_return={UNLOCK_AND_RETURN:#x}",
            "-o", "zap.elf", "zap.o")
        run(tools / "llvm-objcopy.exe", "-O", "binary", "--only-section=.text",
            "zap.elf", "zap.bin")
        return (work / "zap.bin").read_bytes()


def _verify_spawn_gate(patched: bytes) -> dict:
    """Execute the reviewed branch for absent, idle and already-running states."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_X21

    results = {}
    for name, zapper, thread, expected in (
        ("absent_zapper", 0, 0, UNLOCK_AND_RETURN),
        ("present_zapper_idle", 1, 0, SPAWN),
        ("present_zapper_running", 1, 1, UNLOCK_AND_RETURN),
    ):
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.mem_map(0, 0x200000)
        cpu.mem_write(0, patched)
        state = 0x180000
        cpu.mem_write(state, bytes(0xB0))
        cpu.mem_write(state, thread.to_bytes(8, "little"))
        cpu.mem_write(state + 0x98, zapper.to_bytes(8, "little"))
        cpu.reg_write(UC_ARM64_REG_X21, state)

        def hook(cpu, address, _size, _user):
            if address in (SPAWN, UNLOCK_AND_RETURN):
                cpu.emu_stop()

        cpu.hook_add(UC_HOOK_CODE, hook)
        cpu.emu_start(ZAP_CAVE, 0, count=20)
        _require(cpu.reg_read(UC_ARM64_REG_PC) == expected,
                 "Zapper worker-start gate changed: " + name)
        results[name] = f"0x{expected:x}"
    return results


def adapt(original: bytes) -> tuple[bytes, dict]:
    """Apply the reviewed magnetometer and absent-Zapper adaptations in order."""
    _require(digest(original) == ORIGINAL_SHA, "Unexpected locked Quest 2 tracker")
    magnetometer_patch, magnetometer_details = magnetometer.adapt(original)
    _require(digest(magnetometer_patch) == MAGNETOMETER_SHA,
             "Magnetometer stage changed before Zapper adaptation")
    _require(magnetometer_patch[ZAP_SITE:ZAP_SITE + 8].hex() == ORIGINAL_ZAP_SITE,
             "Unexpected SelftrackState worker-start site")
    _require(not any(magnetometer_patch[ZAP_CAVE:RX_END]),
             "Tracking adapter Zapper code cave is not empty")
    code = _assemble(ZAP_CAVE)
    _require(bool(code) and ZAP_CAVE + len(code) <= RX_END,
             "Zapper adapter does not fit the unused RX padding")

    out = bytearray(magnetometer_patch)
    out[ZAP_CAVE:ZAP_CAVE + len(code)] = code
    delta = ZAP_CAVE - ZAP_SITE
    _require(delta > 0 and delta % 4 == 0 and delta < 1 << 27,
             "Zapper worker-start branch is out of range")
    struct.pack_into("<I", out, ZAP_SITE, 0x14000000 | (delta >> 2))

    phoff = struct.unpack_from("<Q", out, 32)[0]
    phentsize, phnum = struct.unpack_from("<HH", out, 54)
    loaded = []
    for index in range(phnum):
        slot = phoff + index * phentsize
        kind, flags, offset, vaddr, _, filesz, memsz, alignment = struct.unpack_from(
            "<IIQQQQQQ", out, slot
        )
        if (kind == 1 and flags == 5
                and vaddr + filesz == magnetometer.CAVE_END + magnetometer_details["adapter_bytes"]):
            loaded.append((slot, vaddr, filesz, memsz, alignment))
    _require(len(loaded) == 1, "Unexpected tracker executable segment")
    slot, vaddr, filesz, memsz, alignment = loaded[0]
    _require(magnetometer.PATCHED_SHA and filesz == memsz
             and vaddr + filesz == magnetometer.CAVE_END + magnetometer_details["adapter_bytes"],
             "Unexpected magnetometer-stage executable segment")
    new_size = ZAP_CAVE + len(code) - vaddr
    _require(new_size <= RX_END - vaddr,
             "Zapper adapter exceeds the RX page gap")
    struct.pack_into("<QQ", out, slot + 32, new_size, new_size)

    patched = bytes(out)
    spawn_gate = _verify_spawn_gate(patched)
    _require(PATCHED_SHA and digest(patched) == PATCHED_SHA,
             "Patched tracker digest mismatch")
    return patched, {
        "source": "locked_quest2_v74_trackingservice_binary_adaptation",
        "original_sha256": ORIGINAL_SHA,
        "magnetometer_stage_sha256": MAGNETOMETER_SHA,
        "patched_sha256": PATCHED_SHA,
        "zapper_start_site": f"0x{ZAP_SITE:x}",
        "zapper_cave": f"0x{ZAP_CAVE:x}",
        "zapper_adapter_bytes": len(code),
        "spawn_gate": spawn_gate,
        "scope": (
            "Keep the magnetometer-null adapter, and skip only the optional "
            "Zapper/RPC worker when createZapStream() returns NULL on VRX. "
            "The state-capability lifecycle remains unchanged."
        ),
        "zapper_provider_present": False,
    }


def install(fs, sources) -> dict:
    original = sources.read(Q2, "system_ext", TRACKER)
    patched, details = adapt(original)
    fs.write(TRACKER, patched)
    return details


def verify(fs, sources, details: dict) -> None:
    expected, _ = adapt(sources.read(Q2, "system_ext", TRACKER))
    _require(fs.read("", "system_ext", TRACKER) == expected,
             "Installed tracker differs from the reviewed adapter")
    _require(digest(expected) == details["patched_sha256"],
             "Installed tracker digest differs from build report")
