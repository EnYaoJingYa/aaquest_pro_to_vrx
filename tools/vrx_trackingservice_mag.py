"""Allow the Quest v74 tracker to start without a physical magnetometer."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import struct
import subprocess
import tempfile

import stage_android_sdk as ndk
from vrx_ext4 import attrs
from vrx_sources import Q2, ROOT


TRACKER = "/bin/trackingservice"
ORIGINAL_SHA = "ca55396b15f2bc6178e0e3b0028d1fc82ee8f952af1412785bddbb57eceaca09"
PATCHED_SHA = "0827345cc66ceb60a8452f65e5deb56217250a4e2c20741e13e7d395de8d95ca"
RESUME = 0x6BBDC
CALL_SITE = 0x6BBC8
ORIGINAL_CALL = "e06f41f9080040f9090140f9e8030d9120013fd6"
CAVE_END = 0x145C20
SOURCE = ROOT / "src/hardware/vrx_trackingservice_mag.S"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _assemble(entry: int) -> bytes:
    tools = ndk.SDK / ndk.LLVM / "bin"
    with tempfile.TemporaryDirectory(prefix=".vrx-mag-", dir=ROOT / "out") as temporary:
        work = Path(temporary)
        environment = dict(os.environ, TMP=str(work), TEMP=str(work))

        def run(*arguments: object) -> None:
            subprocess.run(
                [str(argument) for argument in arguments],
                cwd=work,
                env=environment,
                timeout=120,
                check=True,
            )

        run(tools / "clang.exe", "--target=aarch64-linux-android32", "-c",
            SOURCE, "-o", "mag.o")
        run(tools / "ld.lld.exe", f"--Ttext={entry:#x}",
            "--entry=vrx_trackingservice_mag", "--no-relax",
            f"--defsym=resume_site={RESUME:#x}", "-o", "mag.elf", "mag.o")
        run(tools / "llvm-objcopy.exe", "-O", "binary", "--only-section=.text",
            "mag.elf", "mag.bin")
        return (work / "mag.bin").read_bytes()


def adapt(original: bytes) -> tuple[bytes, dict]:
    _require(digest(original) == ORIGINAL_SHA, "Unexpected locked Quest 2 tracker")
    _require(original[CALL_SITE:CALL_SITE + 20].hex() == ORIGINAL_CALL,
             "Unexpected createMagSensor consumer")
    _require(not any(original[CAVE_END:0x146000]), "Tracking code cave is not empty")
    code = _assemble(CAVE_END)
    _require(bool(code) and CAVE_END + len(code) <= 0x146000,
             "Tracking adapter does not fit the unused RX padding")

    out = bytearray(original)
    out[CAVE_END:CAVE_END + len(code)] = code
    delta = CAVE_END - CALL_SITE
    _require(delta > 0 and delta % 4 == 0 and delta < 1 << 27,
             "Tracking adapter branch is out of range")
    struct.pack_into("<I", out, CALL_SITE, 0x14000000 | (delta >> 2))

    phoff = struct.unpack_from("<Q", out, 32)[0]
    phentsize, phnum = struct.unpack_from("<HH", out, 54)
    loaded = []
    for index in range(phnum):
        slot = phoff + index * phentsize
        kind, flags, offset, vaddr, _, filesz, memsz, alignment = struct.unpack_from(
            "<IIQQQQQQ", out, slot
        )
        if kind == 1 and flags == 5 and offset + filesz == CAVE_END:
            loaded.append((slot, vaddr, filesz, memsz, alignment))
    _require(len(loaded) == 1, "Unexpected tracker executable segment")
    slot, vaddr, filesz, memsz, alignment = loaded[0]
    _require(vaddr + filesz == CAVE_END and filesz == memsz,
             "Unexpected tracker segment base")
    new_size = filesz + len(code)
    _require(new_size <= filesz + (0x146000 - CAVE_END),
             "Tracking adapter exceeds the RX page gap")
    struct.pack_into("<QQ", out, slot + 32, new_size, new_size)

    patched = bytes(out)
    _require(digest(patched) == PATCHED_SHA, "Patched tracker digest mismatch")
    return patched, {
        "source": "locked_quest2_v74_trackingservice_binary_adaptation",
        "original_sha256": ORIGINAL_SHA,
        "patched_sha256": PATCHED_SHA,
        "call_site": f"0x{CALL_SITE:x}",
        "cave_entry": f"0x{CAVE_END:x}",
        "adapter_bytes": len(code),
        "scope": (
            "Keep the stock IMag path when createMagSensor() returns an object; "
            "if VRX has no IMag provider and returns NULL, zero only the local "
            "magnetometer description so real IMU and camera providers can start."
        ),
    }


def install(fs, sources) -> dict:
    original = sources.read(Q2, "system_ext", TRACKER)
    patched, details = adapt(original)
    fs.write(TRACKER, patched)
    return details


def verify(fs, sources, details: dict) -> None:
    expected, _ = adapt(sources.read(Q2, "system_ext", TRACKER))
    _require(fs.read("", "system_ext", TRACKER) == expected,
             "Installed tracker differs from the reviewed magnetometer adaptation")
    _require(digest(expected) == details["patched_sha256"],
             "Installed tracker digest differs from build report")
