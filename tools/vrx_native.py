"""Compile the headset-side observation component and exercise its actual AArch64 code."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

import stage_android_sdk as ndk
from vrx_inspect import controller_geometry, camera_profile
from vrx_sources import BOARD, ROOT, Sources

SOURCE = ROOT / "src/hardware"
LIB = "libvrx_observation.so"
OBSERVER = "vrx-nordic-observe"
CLIENT = "/lib64/hal_nordic_client.so"
PRODUCER = "/lib64/hw/vendor.shadowcreator.hardware.nordic@1.0-impl.so"
HAL = "/lib64/vendor.shadowcreator.hardware.nordic@1.0.so"
EVENT_READER = "/priv-app/ScHandShankOpenxrPlugin/lib/arm64/libcontroller_helper.so"
EVENT_APP = "/priv-app/ScHandShankOpenxrPlugin/ScHandShankOpenxrPlugin.apk"
NORDIC_ABI = {
    CLIENT: "25ec128659d9194d7e7ec0a03047c1e19caeb22dcfdc1d8318452f872077b4e0",
    PRODUCER: "7372cf03e039ff0cd82724a1fea460310721aef99717df84ae843af44f4c79d6",
    HAL: "05397e0cbf6925fab2ff99800e74488a8f31a0fd5797eabf9132adde94bd9431",
}

OBSERVATION_CACHE = ROOT / "out/engineering/.cache/native"
OBSERVATION_CACHE_SCHEMA = 2
OBSERVATION_TOOLS = {
    "partition_formats", "stage_android_sdk", "verify_factory_inputs",
    "vrx_abi", "vrx_android_libs", "vrx_board_tree", "vrx_button_path",
    "vrx_calibration", "vrx_camera_observe", "vrx_cms", "vrx_constellation",
    "vrx_controller_factory", "vrx_discovery", "vrx_display", "vrx_ext4",
    "vrx_guest", "vrx_hand_imu", "vrx_hidl", "vrx_inspect", "vrx_native",
    "vrx_pair_filter", "vrx_queue", "vrx_receiver_time", "vrx_ring_model",
    "vrx_sensor_start", "vrx_sources",
}


def _implementation_fingerprint() -> str:
    """Bind cached validation to every source and recipe that can change it."""
    result = hashlib.sha256()
    paths = [ROOT / "tools" / (name + ".py") for name in sorted(OBSERVATION_TOOLS)]
    paths.extend(item for item in sorted(SOURCE.iterdir())
                 if item.is_file() and item.suffix in {".cpp", ".h", ".S"})
    paths.append(ROOT / "device/vrx.json")
    for path in paths:
        relative = path.relative_to(ROOT).as_posix().encode("utf-8")
        result.update(relative + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return result.hexdigest()


def _observation_cache_key(sources: Sources, config: dict) -> str:
    pins = []
    for name, pin in sorted(sources.pins.items()):
        if not isinstance(pin.get("bytes"), int) or not isinstance(pin.get("sha256"), str):
            raise ValueError("Unrecognized input pin for observation cache: " + name)
        pins.append([name, pin["bytes"], pin["sha256"]])
    payload = {
        "schema": OBSERVATION_CACHE_SCHEMA,
        "sources": pins,
        "config": config,
        "implementation": _implementation_fingerprint(),
        "toolchain": [ndk.NDK, ndk.SDK_DIGEST, sys.version],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _load_observation_cache(key: str) -> tuple[dict[str, bytes], dict] | None:
    folder = OBSERVATION_CACHE / ("observation-" + key)
    receipt_path = folder / "receipt.json"
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if (receipt.get("schema") != OBSERVATION_CACHE_SCHEMA
                or receipt.get("key") != key):
            return None
        wanted = receipt.get("files")
        if (not isinstance(wanted, dict) or LIB not in wanted
                or "report.json" not in wanted):
            return None
        files = {}
        for name, expected in wanted.items():
            if (not isinstance(name, str) or not name or Path(name).name != name
                    or not isinstance(expected, str)):
                return None
            path = folder / name
            if path.is_symlink() or not path.is_file():
                return None
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != expected:
                return None
            files[name] = data
        report = json.loads(files["report.json"])
        if report.get("sha256") != hashlib.sha256(files[LIB]).hexdigest():
            return None
        return files, report
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        return None


def _store_observation_cache(key: str, publish: Path) -> None:
    folder = OBSERVATION_CACHE / ("observation-" + key)
    if folder.exists():
        return
    temporary = None
    try:
        files = {}
        for path in sorted(publish.iterdir()):
            if path.is_symlink() or not path.is_file() or Path(path.name).name != path.name:
                raise ValueError("Unexpected observation publish entry")
            files[path.name] = path.read_bytes()
        if LIB not in files or "report.json" not in files:
            raise ValueError("Incomplete observation publish output")
        OBSERVATION_CACHE.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".observation-", dir=OBSERVATION_CACHE))
        for name, data in files.items():
            (temporary / name).write_bytes(data)
        receipt = {
            "schema": OBSERVATION_CACHE_SCHEMA,
            "key": key,
            "files": {name: hashlib.sha256(data).hexdigest()
                      for name, data in sorted(files.items())},
        }
        (temporary / "receipt.json").write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        os.replace(temporary, folder)
        temporary = None
    except (OSError, ValueError):
        # A cache is an accelerator only; the validated build remains usable.
        return
    finally:
        if temporary is not None and temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)


def compile_observer(work: Path, sources: Sources) -> bytes:
    """Build the manual receiver probe for the verified S1154 memory ABI."""
    ndk.verify_local()
    for member, digest in NORDIC_ABI.items():
        if hashlib.sha256(sources.read(BOARD, "vendor", member)).hexdigest() != digest:
            raise ValueError("Unsupported Nordic interface: " + member)
    tools = ndk.SDK / ndk.LLVM / "bin"
    binary = work / OBSERVER
    subprocess.run([tools / "clang++.exe", "--target=aarch64-linux-android30", "-std=c++17", "-O2",
                    "-Wall", "-Wextra", "-Werror", "-fno-exceptions", "-fno-rtti", "-fPIE", "-pie",
                    "-nostdlib++", "-Wl,--no-undefined,-z,relro,-z,now", SOURCE / "nordic_observe.cpp",
                    SOURCE / "vrx_nordic.cpp", "-ldl", "-o", binary], check=True, cwd=work)
    return binary.read_bytes()


def header(geometry: dict, config: dict) -> str:
    """Emit float arrays from factory values, never from a headset pose capture."""
    cameras = config["cameras"]["tracking"] + config["cameras"]["ctrl-tracking"]
    if len(set(cameras)) != 4 or not all(0 <= pixel < 32 for pixel in cameras):
        raise ValueError("Expected four independent tracking cameras")
    mask = sum(1 << i for i in cameras)
    count = config["controller"]["led_count"]
    lines = [f"constexpr uint32_t kGrayMask = {mask}u;", f"constexpr uint32_t kNumLeds = {count};"]
    for side in ("Left", "Right"):
        hand = geometry["hands"][side]
        lines.append(f"constexpr VrxLed k{side}Leds[kNumLeds] = {{")
        for p, normal in zip(hand["leds_pos"], hand["leds_normal"], strict=True):
            vals = ["{" + ",".join(f"{num:.9f}f" for num in triple) + "}" for triple in (p, normal)]
            lines.append("{" + ",".join(vals) + "},")
        lines.append("};")
    return "\n".join(lines + [""])


def stock_imu_reference(implementation: bytes):
    """Run only S1154's in-memory packet math with synthetic data, without entering the HAL."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X29,
                                     UC_ARM64_REG_PC, UC_ARM64_REG_SP)

    if hashlib.sha256(implementation).hexdigest() != NORDIC_ABI[PRODUCER]:
        raise ValueError("Unrecognized S1154 Nordic decoder")
    machine = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    machine.mem_map(0x7000, 0x3000)
    machine.mem_write(0x7000, implementation[0x7000:0xa000])
    machine.mem_map(0xc000, 0x5000)
    packet, frame, stack = 0xd000, 0xf000, 0xe000
    machine.mem_write(0xc768, struct.pack("<Q", packet))
    machine.mem_write(0xc790, struct.pack("<Q", 0x10000))
    # S1154 GOT entries for last_left_data_time and last_right_data_time.
    machine.mem_write(0xc7b0, struct.pack("<QQ", 0xdae8, 0xdaf8))

    def execute(begin, end):
        machine.emu_start(begin, end, count=180)
        if machine.reg_read(UC_ARM64_REG_PC) != end:
            raise ValueError("Unexpected S1154 packet branch")

    def decode(data, ticks, shared=None):
        machine.mem_write(packet, data)
        machine.mem_write(frame - 0x18, struct.pack("<Q", ticks))
        machine.reg_write(UC_ARM64_REG_X29, frame)
        machine.reg_write(UC_ARM64_REG_SP, stack)
        execute(0x788c, 0x78c0)  # prepare formatIMU arguments
        fmt = machine.reg_read(UC_ARM64_REG_X1)
        output = machine.reg_read(UC_ARM64_REG_X0)
        execute(0x73ac, 0x7504)  # six IMU values, exclude the controller rotation estimate
        machine.reg_write(UC_ARM64_REG_X29, frame)
        machine.reg_write(UC_ARM64_REG_SP, stack)
        execute(0x78c4, 0x7964)  # retain receiver tick representation
        values = bytes(machine.mem_read(output, 24))
        time = bytes(machine.mem_read(stack + 0x28, 8))
        if shared is not None:
            # Use S1154's real channel selection and stores. Stop before
            # callbacks, then execute only the matching write-index store.
            machine.mem_write(0x10000, struct.pack("<Q", shared))
            machine.reg_write(UC_ARM64_REG_X0 + 8, shared)
            if data[0] == 255:
                execute(0x7964, 0x7a14)
                execute(0x7b30, 0x7b34)
            else:
                execute(0x7964, 0x7ad4)
                execute(0x7b88, 0x7b8c)
            return time + values[12:] + values[:12]
        return values + struct.pack("<II", fmt, data[0]) + time

    def write_observation(data, ticks, ring):
        address = 0x20000
        machine.mem_write(address, ring)
        values = decode(data, ticks, address)
        return bytes(machine.mem_read(address, len(ring))), values

    def channel_evidence(channel, heads):
        # Execute only the timestamp destination selection and the read-only
        # Get_Connect_State. No HAL callbacks or command helpers.
        machine.mem_write(0xdae8, bytes(24))
        machine.reg_write(UC_ARM64_REG_X0 + 22, 123456)
        execute(0x7b60 if channel == 0 else 0x7bb8, 0x7bc4)
        times = struct.unpack("<Q8xQ", machine.mem_read(0xdae8, 24))
        machine.mem_write(0x10000, struct.pack("<Q", 0x20000))
        machine.mem_write(0x20000, struct.pack("<ii", *heads))
        machine.reg_write(UC_ARM64_REG_X0 + 8, stack)
        execute(0x9c34, 0x9c6c)
        return times, struct.unpack("<I", machine.mem_read(stack + 0x24, 4))[0]

    machine.mem_map(0x20000, 0x80000)
    def link_evidence(channel):
        # Use the producer's last ring for both S1154 getters.
        values = []
        for start, end in ((0x9c34, 0x9c6c), (0x9c70, 0x9cd8)):
            machine.reg_write(UC_ARM64_REG_X0 + 1, channel)
            machine.reg_write(UC_ARM64_REG_X0 + 8, stack)
            execute(start, end)
            values.append(struct.unpack("<i", machine.mem_read(stack + 0x24, 4))[0])
        return tuple(values)

    return decode, write_observation, channel_evidence, link_evidence


COMMAND = "/lib64/libnordic_command.so"
COMMAND_SHA = "e1173f69aeb59281ef574b109ac462ec07652739dd430cc1c52b3671a90ad6c9"


def fresh_bond_reader(command: bytes) -> bytes:
    """On S1154, direct foreground binds do not update the HAL's private cache."""
    if hashlib.sha256(command).hexdigest() != COMMAND_SHA:
        raise ValueError("Unrecognized Nordic command library")
    data = bytearray(command)
    # Always call the original read-only type 5 query. Return its signed
    # result even on failure so Nordic_Get_Bind_State does not wake a stale bond.
    for pc, before, after in (
        (0x2f08, 0x340001c8, 0xd503201f),  # cbz w8, cached -> nop
        (0x2f30, 0x1a89a009, 0x2a0003e9),  # csel w9,w0,w9,ge -> mov w9,w0
    ):
        if struct.unpack_from("<I", command, pc) != (before,):
            raise ValueError("Unexpected S1154 get_bind_state branch")
        struct.pack_into("<I", data, pc, after)
    return bytes(data)


def check_bond_reader(installed: bytes) -> dict:
    """Run the exported board function. Stop at the I/O boundary, never contact a receiver."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2,
                                     UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP)

    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x2000, 0x6000)
    cpu.mem_write(0x2000, installed[0x2000:0x3000])
    cpu.mem_write(0x4270, installed[0x4270:0x4274])
    cpu.mem_write(0x5248, struct.pack("<Q", 0x6398))
    cpu.mem_write(0x5260, struct.pack("<Q", 0x63a0))
    cpu.mem_write(0x7000, struct.pack("<I", 0x14000000))  # trap an early cached return
    checks = 0
    for refresh in (-1, 0, 1):
        for cached in (-1, 0, 1, 16, 17):
            for observed in (-1, 0, 1, 16, 17):
                cpu.mem_write(0x6398, struct.pack("<i4xi", cached, refresh))
                cpu.mem_write(0x6400, b"FAIL")
                cpu.reg_write(UC_ARM64_REG_X0, 0x6400)
                cpu.reg_write(UC_ARM64_REG_SP, 0x7ff0)
                cpu.reg_write(UC_ARM64_REG_LR, 0x7000)
                cpu.emu_start(0x4270, 0x2980, count=24)
                args = tuple(cpu.reg_read(reg) for reg in (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2))
                if (cpu.reg_read(UC_ARM64_REG_PC) != 0x2980 or args != (5, 1, 0)
                        or cpu.reg_read(UC_ARM64_REG_LR) != 0x2f1c):
                    raise ValueError("Missing or incorrect Nordic bond query")
                cpu.reg_write(UC_ARM64_REG_X0, observed & 0xffffffff)
                cpu.emu_start(0x2f1c, 0x7000, count=20)
                if (cpu.reg_read(UC_ARM64_REG_PC) != 0x7000 or cpu.reg_read(UC_ARM64_REG_X0)
                        or cpu.reg_read(UC_ARM64_REG_SP) != 0x7ff0
                        or cpu.mem_read(0x6400, 4) != struct.pack("<i", observed)):
                    raise ValueError("Nordic read result hidden by stale bond")
                checks += 1
    return {"query_opcode": 5, "replayed": checks, "hardware_io": False,
            "installed_sha256": hashlib.sha256(installed).hexdigest()}


def cached_bond_evidence(command: bytes) -> list[dict]:
    """Replay the S1154 result selection after the I/O call. No request is issued."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_X19, UC_ARM64_REG_PC

    if hashlib.sha256(command).hexdigest() != COMMAND_SHA:
        raise ValueError("Unrecognized Nordic command library")
    if 0x2b50 + command[0x1328+5]*4 != 0x2d10 or command[0x1607:0x1609] != b":\0":
        raise ValueError("Unexpected binding reply parser")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x2000, 0x5000)
    cpu.mem_write(0x2000, command[0x2000:0x3000])
    cpu.mem_write(0x5248, struct.pack("<Q", 0x6398))
    rows = []
    for cached, result, expected in ((-1, -1, 0), (17, -1, 17), (1, 0, 0), (0, 16, 16)):
        cpu.mem_write(0x6398, struct.pack("<i", cached))
        cpu.reg_write(UC_ARM64_REG_X0, result & 0xffffffff)
        cpu.reg_write(UC_ARM64_REG_X19, 0x6400)
        cpu.emu_start(0x2f1c, 0x2f3c, count=10)
        output = struct.unpack("<i", cpu.mem_read(0x6400, 4))[0]
        if cpu.reg_read(UC_ARM64_REG_PC) != 0x2f3c or output != expected:
            raise ValueError("Unexpected binding cache selection")
        rows.append({"cached": cached, "query_result": result, "returned_state": output})
    return rows


def receiver_replies(sources: Sources, command: bytes):
    from vrx_discovery import kernel_replies
    from vrx_receiver_time import clock_evidence

    with sources.source(BOARD + "/partitions/boot_b.img").open("rb") as stream:
        header = stream.read(4096)
        if (header[:8] != b"ANDROID!" or struct.unpack_from("<2I", header, 36) != (4096, 2)):
            raise ValueError("Unexpected S1154 boot header")
        code = stream.read(struct.unpack_from("<I", header, 8)[0])
    replies, spi = kernel_replies(code, command)
    return replies, clock_evidence(code, command), spi


def stock_event_reader(helper: bytes):
    """Run the S1154 event loads only. Avoid JNI calls, pose prediction and device access."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_PC

    if hashlib.sha256(helper).hexdigest() != "6bf031729b65edc3305c3be3726135e4a2179fdb1f13b3c06f5c7419272560ea":
        raise ValueError("Unexpected event reader")
    for address, name in ((0x684e, "timestamp"), (0x68b5, "buttonState"), (0x68c3, "touchState"),
                          (0x68ce, "analog"), (0x68d5, "battery")):
        if not helper.startswith(name.encode() + b"\0", address):
            raise ValueError("Event field changed: " + name)
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x2000, 4096)
    cpu.mem_write(0x2000, helper[0x2000:0x3000])
    cpu.mem_map(0xa000, 4096)
    base = 0x20000
    cpu.mem_map(base, 0x80000)
    cpu.mem_write(0xa0a0, struct.pack("<Q", base))

    def run(start, end):
        cpu.emu_start(start, end, count=32)
        if cpu.reg_read(UC_ARM64_REG_PC) != end:
            raise ValueError("Unexpected event branch")

    def read(mapping, channel):
        index, = struct.unpack_from("<i", mapping, channel * 4)
        if index not in range(1000):
            raise ValueError("No fresh event")
        cpu.mem_write(base, mapping)
        for reg, value in ((24, 0xa000), (19, 0xa000), (20, index), (0, 0xa200)):
            cpu.reg_write(UC_ARM64_REG_X0 + reg, value)
        start, end = (0x2a34, 0x2a74) if channel else (0x2b7c, 0x2ba4)
        run(start, end)
        fields = [cpu.reg_read(UC_ARM64_REG_X0 + r) for r in (3, 21, 22, 23)]
        run(0x2b20 if channel else 0x2c48, 0x2c74)
        return struct.pack("<QIII", *fields) + bytes(cpu.mem_read(0xa200, 16))

    return read


def stock_input_ranges(sources: Sources) -> dict:
    """Recover the S1154 ShadowCreatorDevice scale operands. Do not install or run the APK."""
    apk = sources.read(BOARD, "system_ext", EVENT_APP)
    if hashlib.sha256(apk).hexdigest() != "b65c3c91143f6bb3875d8837bab128c793ec8727c5346529c864476f4365118c":
        raise ValueError("Review S1154 input event layout")
    with zipfile.ZipFile(io.BytesIO(apk)) as archive:
        dex = archive.read("classes.dex")
    method = 0x36850c
    # DEX locations are in 16-bit code units. Verify array indices, sub/div
    # direction and button masks before reading the immediate operands.
    for pc, code in ((0x009, "dd030201dd040202dd05020413060800b562"), (0x0ac, "124c"),
                     (0x238, "4402020715037041c9321504003fc74215050040c852"),
                     (0x24f, "180a"), (0x29e, "1503"), (0x2b3, "13052100"),
                     (0x2bb, "44050508a7050305c935"), (0x2f3, "44060605a7060306c936")):
        if not dex.startswith(bytes.fromhex(code), method + 2*pc):
            raise ValueError(f"Unexpected S1154 input operation at {pc:#x}")

    def high_float(pc):
        return struct.unpack("<f", bytes(2) + dex[method+2*pc+2:method+2*pc+4])[0]

    player = sources.read(BOARD, "system_ext", "/app/LenovoPlayer/LenovoPlayer.apk")
    if hashlib.sha256(player).hexdigest() != "cb971ab37f12bcb383676e6e99cd565c1a8244ea7f3646a97b92897ae9435280":
        raise ValueError("Review S1154 controller battery units")
    with zipfile.ZipFile(io.BytesIO(player)) as archive:
        gauge = archive.read("classes.dex")
    # JoystickInterfaceManager.getBattery: integer level / 10, rounded to hundredths.
    if not gauge.startswith(bytes.fromhex("824115022041c9211502c842c8217110098901000a018211c921"), 0x280f12):
        raise ValueError("Unexpected S1154 controller battery conversion")
    return {"battery_steps": 10, "stick_max": high_float(0x23a), "stick_center": high_float(0x23d),
            "stick_multiplier": high_float(0x240), "dead_zone": struct.unpack_from("<d", dex, method + 2*0x24f + 2)[0],
            "released": high_float(0x29e), "physical_range_verified": False}


def smoke(binary: Path, symbols: str, geometry: dict, implementation: bytes, rig: list,
          helper: bytes, ranges: dict, replies: tuple, command: bytes) -> tuple[dict, bytes]:
    """Execute the linked instructions with synthetic buffers. No HAL or device behavior is inferred."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_LR, UC_ARM64_REG_SP

    names = {row.split()[-1]: int(row.split()[0], 16) for row in symbols.splitlines()
             if " T vrx_" in row}
    data = binary.read_bytes()
    if data[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", data, 18)[0] != 183:
        raise ValueError("Expected AArch64 ELF")
    start = struct.unpack_from("<Q", data, 32)[0]
    size, count = struct.unpack_from("<HH", data, 54)
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    base, buf, stop = 0x100000, 0x300000, 0x600000
    cpu.mem_map(base, 0x600000)
    for i in range(count):
        kind, _, offset, address, _, length, mem, _ = struct.unpack_from("<II6Q", data, start + i*size)
        if kind == 1:
            if address + mem >= buf - base or offset + length > len(data):
                raise ValueError("ELF load region out of range")
            cpu.mem_write(base + address, data[offset:offset+length])

    def call(name, *params):
        for i, param in enumerate(params):
            cpu.reg_write(UC_ARM64_REG_X0 + i, param)
        cpu.reg_write(UC_ARM64_REG_SP, stop - 0x1000)
        cpu.reg_write(UC_ARM64_REG_LR, stop)
        cpu.emu_start(base + names["vrx_" + name], stop, count=10_000_000)
        from unicorn.arm64_const import UC_ARM64_REG_PC
        if cpu.reg_read(UC_ARM64_REG_PC) != stop:
            raise RuntimeError("ARM64 probe did not return")
        return cpu.reg_read(UC_ARM64_REG_X0)

    checks = []
    def check(ok, name):
        if not ok:
            raise ValueError("ARM64 probe failed: " + name)
        checks.append(name)

    from vrx_calibration import error

    sample = bytearray(struct.pack("<4Q", 2_000_000_000, 19_200_000, 2_000_000_200, 19_200_000))
    for motion in ((19_171_200, 1_998_700_000, 1, 2, 3), (19_190_400, 1_999_700_000, 3, 6, 9),
                   (19_180_800, 1_999_200_000, 7, 8, 9), (19_000_000, 1_995_000_000, 25, 0, 0)):
        sample.extend(struct.pack("<QQ3f4x", *motion))
    sample.extend(struct.pack("<2Q", 28_800, 19_200_000))
    expected = struct.pack("<5Q7fI", 1_999_000_100, 1_999_000_100, 1_999_700_000, 0,
                           2**64 - 1, 25.0, 4, -2, 6, 8, -7, 9, 0)
    cpu.mem_write(buf, bytes(sample))
    check(call("pair_imu", buf, buf+512) == 0 and cpu.mem_read(buf+512, 72) == expected,
          "HMD FMQ timing, axes and paired acceleration")
    paired_packet = bytes(cpu.mem_read(buf+512, 72))
    stamp, = struct.unpack_from("<Q", paired_packet)
    for current, previous, failed, live, label in (
            (stamp+100_000_000, stamp, 0, 1, "within age limit"),
            (stamp+100_000_001, stamp, 0, 0, "stalled capture"),
            (stamp+1, stamp, 1, 0, "failed SSC channel"),
            (stamp-1, stamp, 0, 0, "clock moved backwards"),
            (stamp, 0, 0, 0, "waiting for first sample")):
        check(call("imu_live", current, previous, failed) == live, "HMD stream admission: " + label)
    sentinel = bytes([0xa5]) * 72
    for offset, pattern, value, error_code, label in (
            (24, "Q", 1, 3, "foreign counter"), (16, "Q", 2_000_051_000, 3, "slow anchor"),
            (96, "Q", 16_000_000, 3, "stale gyro"), (128, "Q", 19_190_000, 5, "future temperature"),
            (168, "Q", 150_000, 5, "stale temperature"), (160, "Q", 10_000, 4, "accel gap"),
            (104, "Q", 1_999_000_000, 6, "receipt before capture"), (48, "f", float("nan"), 2, "invalid axis"),
            (72, "Q", 2_000_000_201, 7, "receipt beyond anchor")):
        fault = sample.copy()
        struct.pack_into("<" + pattern, fault, offset, value)
        cpu.mem_write(buf, bytes(fault))
        cpu.mem_write(buf+512, sentinel)
        check(call("pair_imu", buf, buf+512) == 2**32-error_code and cpu.mem_read(buf+512, 72) == sentinel,
              "HMD rejects " + label)

    residuals = []
    for index, camera in enumerate(rig):
        cpu.mem_write(buf, camera["native_input"])
        check(call("display_from_camera", buf, buf+512) == 0, f"calibrated camera {index}")
        actual = struct.unpack("<12d", cpu.mem_read(buf+512, 96))
        residual = error(actual, camera["display_from_optical"])
        check(residual <= 1e-7, f"camera {index} via IMU and RGB-left")
        residuals.append(residual)
    # Reject a reflected basis before it can change hand or eye assignment.
    reflected = bytearray(rig[0]["native_input"])
    struct.pack_into("<d", reflected, 24*8, -1.0)
    cpu.mem_write(buf, bytes(reflected))
    check(call("display_from_camera", buf, buf+512) == 0xffffffff, "reject reflected reference")
    decode, write_observation, channel_evidence, link_evidence = stock_imu_reference(implementation)
    packet = bytearray(26)
    ticks = 0x12345678abcdeff0
    for fmt in (0, 1):
        for tag in (0, 255):
            packet[0], packet[1] = tag, 0x23
            packet[23], packet[24] = (fmt << 5) | 31, 0xfe
            struct.pack_into("<6h", packet, 8, -32768, 32767, -1, 0, 1, 12345)
            cpu.mem_write(buf, bytes(packet))
            expect = decode(bytes(packet), ticks)
            check(call("decode_controller_imu", buf, 26, ticks, buf+64) == 0 and
                  cpu.mem_read(buf+64, 40) == expect, f"S1154 IMU format {fmt}, tag {tag}")
    packet[24] |= 1
    cpu.mem_write(buf, bytes(packet))
    check(call("decode_controller_imu", buf, 26, ticks, buf+64) == 0xfffffff6 and
          cpu.mem_read(buf+64, 40) == bytes(40), "unsupported IMU format")
    check(call("decode_controller_imu", buf, 25, ticks, buf+64) == 0xffffffff, "short controller packet")
    size = 8 + 2*1000*256
    cursor, output = buf + 0x90000, buf + 0x90100
    original_event = stock_event_reader(helper)

    time_ref = buf+0x90300

    def bracket(mono, offset=0, half_width=0):
        cpu.mem_write(time_ref, struct.pack("<3Q", mono-half_width, mono+offset, mono+half_width))
        return time_ref

    def next_sample(channel, session=1):
        code = call("next_nordic", buf, size, session, cursor + 64*channel, output, time_ref)
        return code, bytes(cpu.mem_read(output, 32))

    ring = struct.pack("<ii", -1, -1) + bytes(size-8)
    cpu.mem_write(buf, ring)
    for channel in (0, 1):
        check(call("open_nordic", buf, size, 1, channel, cursor+64*channel, bracket(1)) == 0 and
              next_sample(channel) == (0xfffffff5, bytes(32)), f"empty channel {channel}")
    bracket(ticks + 0x2000)
    packet[24] = 0
    for channel, tag in ((1, 0), (0, 255)):
        packet[0] = tag
        packet[20:] = bytes((0x12, 0x95, 0x60, (channel << 5) | 0x0c, 0x52 + channel*2, 0x1b))
        ring, expected = write_observation(bytes(packet), ticks, ring)
        cpu.mem_write(buf, ring)
        check(next_sample(channel) == (0, expected),
              f"original Nordic producer to native reader channel {channel}")
        event = original_event(ring, channel)
        check(event == expected[:8] + cpu.mem_read(output+32, 28)
              and struct.unpack("<QIII4f", event)[1:] == (9+channel, 0, 9, 3, 6, 10, 13),
              f"S1154 button, touch, battery and analog fields channel {channel}")
        check(next_sample(channel) == (0xfffffff5, bytes(32)) and cpu.mem_read(output+32, 28) == bytes(28),
              f"no input from stale sample channel {channel}")
    check(cpu.mem_read(buf, size) == ring, "Nordic mapping unchanged")
    check(next_sample(0, 2) == (0xfffffffe, bytes(32)), "old receiver session")
    check(call("open_nordic", buf, size-1, 2, 0, cursor, bracket(1)) == 0xffffffff, "short Nordic mapping")
    ring = struct.pack("<i", 999) + ring[4:]
    cpu.mem_write(buf, ring)
    check(call("open_nordic", buf, size, 2, 0, cursor, bracket(1)) == 0 and next_sample(0, 2)[0] == 0xfffffff5,
          "no pre-wake history")
    bracket(ticks + 0x2000)
    ring, expected = write_observation(bytes(packet), ticks+0x100, ring)
    cpu.mem_write(buf, ring)
    check(next_sample(0, 2) == (0, expected), "original Nordic writer wraps to slot zero")
    check(original_event(ring, 0) == expected[:8] + cpu.mem_read(output+32, 28), "wrapped event fields")
    # Isolate the consumer layout from the producer's constant zero touch field.
    # A nonzero fixture must not alias a button, battery or analog sample.
    fixture = bytearray(ring)
    struct.pack_into("<I", fixture, 0, 1)
    fixture[264:520] = ring[8:264]
    struct.pack_into("<Q", fixture, 264+0x28, ticks+0x400)
    struct.pack_into("<IB", fixture, 264+0x74, 0x11223344, 7)
    cpu.mem_write(buf, bytes(fixture))
    check(next_sample(0, 2)[0] == 0 and
          original_event(bytes(fixture), 0) == cpu.mem_read(output, 8) + cpu.mem_read(output+32, 28),
          "event fields remain independent")
    cpu.mem_write(buf, ring)
    check(call("open_nordic", buf, size, 2, 0, cursor, bracket(1)) == 0, "restore cursor after event fixture")
    cpu.mem_write(buf+8+0x28, struct.pack("<Q", ticks+0x200))
    check(next_sample(0, 2) == (0xfffffff4, bytes(32)), "reader overtaken")
    cpu.mem_write(buf, struct.pack("<i", 1000))
    check(next_sample(0, 2) == (0xfffffff3, bytes(32)), "out-of-range producer")

    # A queued pre-wake packet must not start a fresh session. A sample
    # newer than the current clock bracket stays available on the next poll.
    sleep = 90_000_000_000
    cpu.mem_write(buf, struct.pack("<ii", -1, -1) + bytes(size-8))
    check(call("open_nordic", buf, size, 3, 0, cursor, bracket(1_000_000, sleep, 500)) == 0,
          "bracketed Nordic boot clock")
    for i, age in enumerate((-1_000, 1_000, 2_000)):
        cpu.mem_write(buf+8+i*256+40, struct.pack("<Q", sleep+1_000_000+age))
    cpu.mem_write(buf, struct.pack("<i", 2))
    check(next_sample(0, 3) == (0xfffffff1, bytes(32)) and
          next_sample(0, 3) == (0xfffffff9, bytes(32)), "skip pre-wake and defer concurrent packet")
    bracket(1_010_000, sleep, 26_000)
    check(next_sample(0, 3) == (0xfffffff9, bytes(32)), "reject wide bracket without consuming")
    bracket(1_020_000, sleep+50, 100)
    for tick in (1_001_000, 1_002_000):
        check(next_sample(0, 3) == (0, struct.pack("<Q", tick)+bytes(24)),
              f"map boot time once without jitter {tick}")
    bracket(1_030_000, sleep*2, 100)
    check(next_sample(0, 3) == (0xfffffff7, bytes(32)), "detect suspend even without new samples")

    for heads, mask in (((-1, -1), 0), ((0, -1), 1), ((-1, 0), 16), ((0, 0), 17)):
        check(channel_evidence(0, heads)[1] == mask, f"S1154 connection indicators {mask}")
    # These must survive the later padded stereo input and both output planes.
    bonds = [buf + 0x220000, buf + 0x220020]

    def begin(request, query=1, mask=3):
        return call("begin_query", bonds[0], request, query, mask)

    def finish(request, data, origin=2):
        cpu.mem_write(buf+128, data)
        return call("finish_query", bonds[0], request, origin, buf+128, len(data))

    def bond_state(channel):
        return struct.unpack("<QIIII", cpu.mem_read(bonds[channel], 24))

    states, empty, (host, left_id, right_id), serials = replies[:4]
    cpu.mem_write(bonds[0], bytes(112))
    check(begin(1) == 0 and begin(2) == 0xfffffff9 and finish(1, states[0], 1) == 0xfffffff2 and
          all(bond_state(c)[2:] == (0, 0, 0) for c in range(2)), "cached zero is not an unbind")
    check(begin(2) == 0 and finish(2, empty) == 0xfffffff3 and begin(3) == 0 and
          finish(3, b"0:1") == 0xfffffff3, "empty ACK and tagless fields rejected")
    for mask, status in enumerate(states):
        check(begin(4+mask) == 0 and finish(4+mask, status) == 0 and all(
              bond_state(c)[2:] == ((2, 1, 0) if mask & (1 << c) else (1, 0, 1))
              and not call("nordic_leds", c, bonds[c], buf) for c in range(2)),
              f"S1154 dual status bits {mask} require separate identities")
    for i, invalid in enumerate((host, right_id, b"LMAC:000000000000", b"LMAC:FFFFFFFFFFFF",
                                 b"LMAC:0X0000000001", left_id[:-2], left_id+b"extra")):
        check(begin(8+i, 2, 0) == 0 and finish(8+i, invalid) == 0xfffffff3 and not bond_state(0)[4],
              f"reject invalid or wrong-side identity {i}")
    check(begin(15, 2, 0) == 0 and finish(15, left_id.rstrip(b"\n")) == 0 and bond_state(0)[4] and not bond_state(1)[4],
          "left usable without waiting for right identity")
    check(begin(16, 4, 0) == 0 and finish(16, b"R"+left_id[1:]) == 0xfffffff3 and
          begin(17, 4, 0) == 0 and finish(17, right_id) == 0, "duplicate identity rejected")
    for channel, side in enumerate(("Left", "Right")):
        times, _ = channel_evidence(channel, (0, 0))
        check(times == ((123456, 0) if channel == 0 else (0, 123456)) and
              call("nordic_side", channel) == ord(side[0]), side + " HAL channel")
        bond = bonds[channel]
        check(bond_state(channel)[2:] == (2, 0, 1) and call("nordic_leds", 1-channel, bond, buf) == 0,
              side + " independent binding and wrong channel rejected")
        ptr = call("nordic_leds", channel, bond, buf)
        n = struct.unpack("<I", cpu.mem_read(buf, 4))[0]
        hand = geometry["hands"][side]
        expect = b"".join(struct.pack("<6f", *pos, *normal)
                          for pos, normal in zip(hand["leds_pos"], hand["leds_normal"], strict=True))
        check(n == 14 and cpu.mem_read(ptr, n*24) == expect, side + " geometry")
        controls = buf + 0x90200 + channel * 64
        cpu.mem_write(controls, bytes(64))

        def buttons(ts, bits=0, axes=(7, 8, 10, 10), epoch=1, touch=0):
            cpu.mem_write(output, struct.pack("<Q24xIII4f4x", ts, bits, touch, 0, *axes))
            rc = call("controls", controls, output, bond, channel, epoch, output+64)
            return rc, *struct.unpack("<4I4f", cpu.mem_read(output+64, 32))

        neutral = (0, 0, 0, 0, 1, 0, 0, 0, 0)
        check(buttons(1, 15, (7, 8, 0, 0)) == neutral and buttons(2, 15, (7, 8, 0, 0)) == neutral,
              side + " no click from held wake controls")
        check(buttons(3, touch=15) == neutral, side + " release and touch alone are not clicks")
        for index, mask in enumerate((1, 16, 32, 64) if not channel else (2, 8, 4, 64)):
            check(buttons(4+2*index, 1 << index)[1:4] == (mask, 0, 0) and
                  buttons(5+2*index)[1:4] == (0, mask, 0), f"{side} switch {index}")
        check(buttons(12, axes=(0, 15, 10, 0))[5:] == (-1, 1, 0, 1)
              and buttons(13, axes=(15, 0, 0, 10))[5:] == (1, -1, 1, 0),
              side + " independent squeeze and trigger")
        check(buttons(14, axes=(8, 7, 5, 5))[5:] == (0, 0, .5, .5)
              and buttons(14)[0] == 0xfffffffa, side + " stick dead zone and duplicate sample")
        check(all(buttons(15, axes=(8, 7, 5, value))[0] == 0xfffffff3
                  for value in (-1, .5, 11, float("nan"))), side + " malformed travel")
        check(buttons(1, axes=(8, 7, 10, 0), epoch=2) == neutral
              and buttons(2, axes=(8, 7, 0, 0), epoch=2)[7:] == (1, 0)
              and buttons(3, epoch=2) == neutral
              and buttons(4, axes=(8, 7, 10, 0), epoch=2)[7:] == (0, 1),
              side + " reconnect re-arms each axis after its own release")
        check(call("controls", controls, output, bonds[1-channel], 1-channel, 3, output+64) == 0xffffffff,
              side + " cannot reuse control state for opposite side")
        def stick(value):
            scaled = (value / ranges["stick_max"] - ranges["stick_center"]) * ranges["stick_multiplier"]
            return 0 if abs(scaled) < ranges["dead_zone"] else scaled

        released = int(ranges["released"])
        for i in range(16):
            travel = i % (released + 1)
            expected = (stick(i), stick(15-i), (released-travel)/released, travel/released)
            values = buttons(5+i, axes=(i, 15-i, travel, released-travel), epoch=2)
            check(values[0] == 0 and all(abs(a-b) <= 1e-6 for a, b in zip(values[5:], expected, strict=True)),
                  f"{side} stock stick and pressure scaling at {i}")
    stride, capacity = 1664, 640 * 480
    left, right = buf + 0x100000, buf + 0x160000
    rows = bytearray()
    a, b = bytearray(), bytearray()
    for row in range(480):
        for channel, ref in enumerate((a, b)):
            value = bytes((row % 256, channel, 173, (row + channel) % 256))
            rows += (value + b"\xff") * 160
            ref += value * 160
        rows += b"\x81" * (stride - 1600)
    cpu.mem_write(buf, bytes(rows))
    check(call("split_raw10", buf, len(rows)-65, stride, left, right, capacity) == 0xffffffff, "truncated row")
    check(call("split_raw10", buf, len(rows), stride, left, right, capacity) == 0 and
          cpu.mem_read(left, capacity) == a and cpu.mem_read(right, capacity) == b, "padded RAW10 split")
    y8 = b"".join(a[i:i+640] + b[i:i+640] + bytes(64) for i in range(0, capacity, 640))
    cpu.mem_write(buf, y8)
    cpu.mem_write(left, bytes(capacity))
    cpu.mem_write(right, bytes(capacity))
    check(call("split_y8", buf, len(y8), 1344, left, right, capacity) == 0 and
          cpu.mem_read(left, capacity) == a and cpu.mem_read(right, capacity) == b, "padded Y8 split")
    check(call("split_y8", buf, len(y8), 1344, left, left+1, capacity) == 0xffffffff and
          call("split_raw10", buf, len(rows), stride, buf+100, right, capacity) == 0xffffffff,
          "overlapping planes rejected")

    def mapped(session, tick):
        code = call("map_tick", buf, session, tick, right)
        return code, struct.unpack("<Q", cpu.mem_read(right, 8))[0]

    cpu.mem_write(buf, struct.pack("<6Q", 1, 0xffff, 65526, 10, 1000, 2000))
    check(mapped(1, 0) == (0, 1500) and mapped(1, 10) == (0, 2000), "hardware counter wrap")
    check(mapped(1, 11) == (0xfffffff7, 0) and mapped(2, 0) == (0xfffffffe, 0), "clock range and resume")
    cpu.mem_write(buf, struct.pack("<6Q", 2, 0xffff, 1000, 900, 1000, 2000))
    check(mapped(2, 1000) == (0xfffffff7, 0), "ambiguous clock reset")

    def release(session, seq, reader):
        code = call("release", left, session, seq, reader, right)
        return code, struct.unpack("<I", cpu.mem_read(right, 4))[0]

    cpu.mem_write(left, bytes(32))
    check(call("acquire", left, 1, 7, 10, 3) == 0 and release(1, 7, 1) == (0, 0) and
          call("acquire", left, 2, 1, 11, 1) == 0xfffffff9, "pending reader across stop")
    check(release(1, 7, 2) == (0, 1) and release(1, 7, 2) == (0xfffffff8, 0) and
          call("acquire", left, 2, 1, 12, 1) == 0xfffffff9, "one driver return pending")
    check(call("returned", left, 1, 7) == 0 and call("acquire", left, 2, 1, 13, 1) == 0 and
          release(1, 7, 1) == (0xfffffffe, 0) and release(2, 1, 1) == (0, 1) and
          call("returned", left, 2, 1) == 0, "old callback cannot release new buffer")

    for span, ns in ((6_000_000_000, 6_000_000_001), (2**63-1, 2**64-2)):
        cpu.mem_write(buf, struct.pack("<6Q", 3, 2**64-1, 0, span, 1, ns+1))
        check(all(mapped(3, t) == (0, 1 + (t*ns)//span) for t in (0, 1, span//2, span-1, span)),
              f"wide counter exact interpolation {span}")

    def cycle(cameras, pulse, session=1, purpose=2, observed=0x4c, epoch=1, trigger=3, side=0x4c):
        frames = b"".join(struct.pack("<4Q2I", 1, 3, 100+i, 200+i, c, purpose) for i, c in enumerate(cameras))
        cpu.mem_write(buf, frames)
        stamp = buf + 256
        if pulse is not None:
            cpu.mem_write(stamp, struct.pack("<4QI4x", epoch, trigger, pulse, pulse+20, observed))
        rc = call("validate_cycle", buf, len(cameras), session, 5, side, stamp if pulse is not None else 0, left)
        return struct.unpack("<i", struct.pack("<I", rc))[0], struct.unpack("<Q", cpu.mem_read(left, 8))[0]

    ids = (0, 4, 1, 5)
    check(cycle(ids, 180) == (0, 20), "measured overlap")
    check(cycle(ids, 205) == (-5, 0), "missed light pulse")
    check(cycle(ids, 180, 2) == (-2, 0), "old session")
    check(cycle((0, 4, 0, 5), 180) == (-3, 0), "duplicate camera")
    check(cycle(ids, None, purpose=1, side=0) == (0, 97), "environment without pulse")
    check(cycle(ids, 180, observed=0x52, side=0x52) == (0, 20), "independent right pulse")
    check(cycle(ids, 180, observed=0x52) == (-4, 0), "other hand cannot confirm light")
    check(cycle(ids, 180, epoch=2) == (-2, 0), "pulse from another session")
    check(cycle(ids, 180, trigger=4) == (-4, 0), "pulse from adjacent hardware trigger")
    check(cycle(ids, None) == (-11, 0), "unobserved light remains unknown")
    check(cycle(ids[:3], 180) == (-1, 0), "short frame array")

    def update(hand, ts, buttons, generation=1, sleeping=0, online=1):
        channel = int(hand == right)
        cpu.mem_write(buf, struct.pack("<QQIIII", generation, ts, buttons, channel, online, sleeping))
        code = call("update_hand", hand, buf, bonds[channel], buf+64)
        return code, *struct.unpack("<4I", cpu.mem_read(buf+64, 16))

    cpu.mem_write(left, bytes(48))
    cpu.mem_write(right, bytes(48))
    check(update(right, 10, 1) == (0,0,0,0,1) and update(right, 11, 1) == (0,0,0,0,1), "wake held")
    check(update(right, 12, 0) == (0,0,0,0,1) and update(right, 13, 1) == (0,1,0,0,1), "new press")
    check(update(left, 10, 0) == (0,0,0,0,1) and update(left, 11, 2) == (0,2,0,0,1), "independent hands")
    check(update(right, 12, 0)[0] == 0xfffffffa, "late packet")
    check(update(right, 14, 0, sleeping=1) == (0,0,0,1,0), "sleep cancels click")
    check(update(left, 12, 0) == (0,0,2,0,1), "other hand releases")
    check(update(left, 13, 1) == (0,1,0,0,1) and
          update(left, 14, 1, online=0xffffffff) == (0xfffffff3,0,0,1,0), "invalid link cancels press")
    check(begin(18, 1, 2) == 0 and finish(18, states[0], 0) == 0xfffffff2 and
          bond_state(1)[2:] == (2, 0, 0) and update(right, 15, 1) == (0xfffffff2,0,0,0,0),
          "query error preserves binding history without activating")
    check(begin(19, 1, 2) == 0 and finish(18, states[0]) == 0xfffffffa and
          bond_state(1)[2:] == (2, 0, 0) and finish(19, states[1][:-2]+b"x\n") == 0xfffffff3 and
          bond_state(1)[2:] == (2, 0, 0), "late or malformed readback cannot unbind")
    check(begin(20, 1, 2) == 0 and finish(20, states[3]) == 0 and
          finish(20, states[0]) == 0xfffffffa and begin(21, 4, 0) == 0 and finish(21, right_id) == 0 and
          update(right, 16, 1) == (0,0,0,0,1) and
          bond_state(0)[2:] == (2, 0, 1), "reconfirmed activation suppresses held wake button")
    # The padded camera fixture reused the controller scratch area.
    channel, bond, controls = 1, bonds[1], buf + 0x90240
    cpu.mem_write(controls, bytes(64))
    check(buttons(20, epoch=2) == neutral, "fresh right stream after camera fixture")
    saved_right = bytes(cpu.mem_read(bond, 32))
    check(buttons(21, 1, epoch=2)[1:4] == (2, 0, 0) and
          begin(22, 1, 2) == 0 and finish(22, states[3]) == 0 and
          begin(23, 4, 0) == 0 and finish(23, right_id) == 0 and
          buttons(22, 1, epoch=2)[1:5] == (0, 0, 0, 1), "same address refresh preserves held press")
    replacement = b"RMAC:1020304050AB\n"
    check(begin(24, 1, 2) == 0 and finish(24, states[3]) == 0 and
          begin(25, 4, 0) == 0 and finish(25, replacement) == 0 and
          buttons(23, 1, epoch=2) == (0xfffffffe, 0, 0, 2, 0, 0, 0, 0, 0) and
          buttons(24, epoch=2) == (0xfffffffe, 0, 0, 0, 0, 0, 0, 0, 0),
          "new address cancels old press once and rejects unread packets")
    cpu.mem_write(buf+256, saved_right)
    check(call("controls", controls, output, buf+256, 1, 3, output+64) == 0xfffffffa and
          buttons(1, 1, (7, 8, 0, 0), epoch=3) == neutral and
          buttons(2, epoch=3) == neutral and buttons(3, 1, epoch=3)[1:4] == (2, 0, 0),
          "old snapshot rejected and replacement holds suppressed until release")
    check(begin(26, 1, 2) == 0 and finish(26, states[1]) == 0 and
          buttons(4, epoch=3)[1:5] == (0, 0, 2, 0) and
          begin(27, 1, 2) == 0 and finish(27, states[3]) == 0 and
          begin(28, 4, 0) == 0 and finish(28, replacement) == 0 and
          buttons(5, epoch=3)[0] == 0xfffffffe and buttons(1, epoch=4) == neutral and
          update(left, 15, 0) == (0,0,0,0,1), "unbind retires only one stream even if same device returns")
    # Consume complete per-hand streams, including changes with no button frame.
    stream_base, frame = buf+0x180000, buf+0x181000
    cpu.mem_write(stream_base, bytes(256))
    cpu.mem_write(buf, struct.pack("<ii", -1, -1) + bytes(size-8))

    def start_stream(c, epoch=1):
        return call("start_hand", stream_base+128*c, buf, size, c, epoch, bonds[0], bracket(1, sleep))

    def poll_stream(c, epoch=1):
        rc = call("read_hand", stream_base+128*c, buf, size, epoch, bonds[0], frame,
                  bracket(ticks+0x10000 if epoch == 3 else 100_000, sleep))
        return (rc, *struct.unpack("<4I", cpu.mem_read(frame, 16)),
                *struct.unpack("<Qi", cpu.mem_read(frame+32, 8)+cpu.mem_read(frame+96, 4)))

    def publish(c, index, tick, bit=0, travel=10):
        slot = buf + 8 + (1000*c + index)*256
        cpu.mem_write(slot+40, struct.pack("<QIff", sleep+tick*1000, bit, 7, 8))
        cpu.mem_write(slot+84, struct.pack("<ff", 10, travel))
        cpu.mem_write(buf+4*c, struct.pack("<i", index))

    hand_flags, ids = [], []
    for c in (0, 1):
        check(start_stream(c) == 0 and start_stream(c) == 0xfffffff9 and
              poll_stream(c)[0] == 0xfffffff5, f"exclusive consumer per hand {c}")
        publish(c, 0, 11)
        check(poll_stream(c) == (0, 0, 0, 0, 1, 11000, 0), f"first fresh sample {c}")
        flags, = struct.unpack("<I", cpu.mem_read(frame+100, 4))
        check(flags and flags == call("quest_hand_flags", c, bonds[c]) and
              not call("quest_hand_flags", 1-c, bonds[c]), f"only verified hand flags on channel {c}")
        hand_flags.append(flags)
        device_id, = struct.unpack("<Q", cpu.mem_read(frame+104, 8))
        check(device_id == int((left_id, replacement)[c][5:], 16)
              and not call("controller_id", 1-c, bonds[c]), f"numeric receiver identity {c}")
        ids.append(device_id)
        publish(c, 1, 12, 1)
        check(poll_stream(c)[1:5] == (1 << c, 0, 0, 1) and poll_stream(c)[0] == 0xfffffff5,
              f"no input repetition during idle {c}")
    cpu.mem_write(buf+4, struct.pack("<i", -1))
    check(poll_stream(1) == (0xfffffffe, 0, 0, 2, 0, 0, 0) and
          poll_stream(1)[3] == 0 and start_stream(1) == 0xfffffffa,
          "loss of receiver index cancels without waiting for another packet")
    publish(1, 0, 30, 1)
    check(start_stream(1, 2) == 0 and poll_stream(1, 2)[0] == 0xfffffff5 and
          call("stop_hand", stream_base+128, 1, frame) == 0xfffffffe, "restart skips history and old stop")
    publish(1, 1, 31, 1, 0)
    check(poll_stream(1, 2) == (0, 0, 0, 0, 1, 31000, 0) and cpu.mem_read(frame+28, 4) == bytes(4),
          "wake remains suppressed on the new cursor")
    publish(0, 2, 13, 1, 13)
    check(poll_stream(0) == (0, 0, 0, 1, 0, 13000, -13), "bad pressure cancels press but preserves IMU")
    record = frame+256
    check(call("button_fields", stream_base, frame, bonds[0], record) == 0xfffffff3,
          "invalid pressure cannot reach the Quest input queue")
    publish(0, 3, 14)
    check(poll_stream(0)[4:] == (1, 14000, 0), "valid release after malformed control")
    publish(0, 4, 15, 1)
    check(poll_stream(0)[1] == 1 and begin(29, 1, 1) == 0 and finish(29, states[3]) == 0 and
          begin(30, 2, 0) == 0 and finish(30, b"LMAC:1020304050AC") == 0 and
          poll_stream(0) == (0xfffffffe, 0, 0, 1, 0, 0, 0) and poll_stream(1, 2)[0] == 0xfffffff5,
          "rebind without new samples retires only the affected stream")
    # Pass actual S1154 packet stores to the reader, and preserve the generated
    # records only in memory until the stock v74 callbacks have consumed them.
    check(call("stop_hand", stream_base+128, 2, frame) == 0 and begin(31) == 0 and
          finish(31, states[3]) == 0 and begin(32, 2, 0) == 0 and finish(32, left_id) == 0 and
          begin(33, 4, 0) == 0 and finish(33, replacement) == 0, "confirmed streams for v74 input")

    snapshot = buf + 0x224000

    def paired(c, request):
        cpu.mem_write(snapshot, b"\xa5" * 784)
        rc = call("paired_identity", bonds[0], c, request, snapshot)
        return rc, bytes(cpu.mem_read(snapshot, 784))

    check(paired(0, 32) == (0xfffffff2, bytes(784)) and paired(2, 33) == (0xffffffff, bytes(784)),
          "reject incomplete and unknown binding without retaining an old record")

    def serial(c):
        return bytes(cpu.mem_read(bonds[0]+80+14*c, 14))

    for i, invalid in enumerate((serials[1], serials[0][:-2], b"LSN:0000000000000", b"LSN:1234567:90123")):
        check(begin(34+i, 8, 0) == 0 and finish(34+i, invalid) == 0xfffffff3 and not any(serial(0)),
              f"serial rejects invalid response {i}")
    check(begin(38, 8, 0) == 0 and finish(38, serials[0], 1) == 0xfffffff2 and not any(serial(0)),
          "serial cache cannot enable streaming")
    check(begin(39, 8, 0) == 0 and begin(40, 16, 0) == 0xfffffff9 and
          finish(38, serials[0]) == 0xfffffffa and finish(39, serials[0]) == 0 and
          serial(0) == serials[0][4:-1]+bytes(1), "fresh left serial without a right response")
    check(paired(0, 32)[0] == 0 and paired(1, 33) == (0xfffffff2, bytes(784)),
          "one side can identify without the other side")
    check(begin(40, 16, 0) == 0 and finish(40, b"R"+serials[0][1:]) == 0xfffffff3 and
          begin(41, 16, 0) == 0 and finish(41, serials[1]) == 0 and
          serial(1) == serials[1][4:-1]+bytes(1), "distinct right serial after rejecting duplicate")

    ring = struct.pack("<ii", -1, -1) + bytes(size-8)
    cpu.mem_write(buf, ring)
    def live(c, mask, sample=frame):
        rc = call("paired_live", bonds[0], stream_base+128*c, sample, mask, snapshot)
        return rc, bytes(cpu.mem_read(snapshot, 784))

    paired_records, live_records = [], []
    for c in range(2):
        request = bond_state(c)[0]
        rc, info = paired(c, request)
        expected = bytearray(784)
        struct.pack_into("<I4xQ", expected, 0, 1, ids[c])
        expected[24:38] = serial(c)
        struct.pack_into("<I", expected, 0x128, hand_flags[c] | 0x200)
        check(rc == 0 and info == expected and paired(c, request - 1) == (0xfffffffa, bytes(784)),
              f"disconnected constellation record, fresh identity only {c}")
        paired_records.append(info)
    calibration_receiver = bytes(cpu.mem_read(bonds[0], 112))
    fixtures = []
    metadata = bytes(range(8, 40))
    # Both switches and pressure already held on wake. Then exercise each
    # switch in isolation, continued presses, and independent analog travel.
    cases = [(15, 10, 10), (15, 10, 10), (0, 0, 0), (1, 0, 0),
             (2, 0, 0), (4, 0, 0), (8, 0, 0), (15, 0, 0), (15, 0, 0)]
    cases += [(0, n, 0) for n in range(11)] + [(0, 0, n) for n in range(11)]
    cases += [(15, 4, 9), (0, 0, 0)]
    for c in range(2):
        check(start_stream(c, 3) == 0, f"begin v74 channel {c}")
        levels = []
        for i, (keys, grip, trigger) in enumerate(cases):
            packet[0] = 255 if c == 0 else 0
            # Bytes 24..25 share the 4-bit grip field across their boundary.
            packet[20:] = bytes((0x12, ((i % 11) << 4) | 5, 0x60, 0x0c, (keys << 1) | (((10-grip) & 7) << 5),
                                 ((10-grip) >> 3) | ((10-trigger) << 1)))
            ring, _ = write_observation(bytes(packet), ticks+i*256, ring)
            cpu.mem_write(buf, ring)
            rc = poll_stream(c, 3)
            cpu.mem_write(record, bytes(8)+metadata+b"\xa5"*40)
            check(not rc[0] and not rc[-1] and
                  call("button_fields", stream_base+128*c, frame, bonds[0], record) == 0,
                  f"S1154 producer to v74 button fields {c}/{i}")
            mask, level = link_evidence(c)
            rc, active = live(c, mask)
            expected = bytearray(paired_records[c])
            struct.pack_into("<B3xf", expected, 16, 1, level*10)
            if rc or active != expected or level != i % 11:
                raise ValueError(f"Incorrect link state on side {c} at event {i}: {rc}, {level}, {mask}")
            if i < 11:
                levels.append(active)
            if not i:
                cpu.mem_write(frame+512, bytes(cpu.mem_read(frame, 128)))
                check(live(c, mask & ~(16 if c else 1)) == (0xfffffffe, paired_records[c]),
                      f"opposite hand cannot connect side {c}")
                check(live(c, 16 if c else 1) == (0, active) and
                      live(c, 0xffffffff) == (0xffffffff, bytes(784)),
                      f"independent activation and invalid link query {c}")
                malformed = bytearray(cpu.mem_read(frame, 128))
                malformed[104] ^= 1
                cpu.mem_write(frame+768, bytes(malformed))
                check(live(c, mask, frame+768) == (0xfffffff2, paired_records[c]),
                      f"reject mismatched device identity {c}")
                malformed[104] ^= 1
                struct.pack_into("<I", malformed, 72, 11)
                cpu.mem_write(frame+768, bytes(malformed))
                check(live(c, mask, frame+768) == (0xfffffff3, paired_records[c]),
                      f"unknown battery code is not a percentage {c}")
            if i == 1:
                check(live(c, mask, frame+512) == (0xfffffffa, paired_records[c]),
                      f"old packet cannot refresh side {c}")
            raw = bytes(cpu.mem_read(record, 80))
            if raw[8:40] != metadata or raw[:8] != struct.pack("<Q", ids[c]) or any(raw[76:]):
                raise ValueError("v74 control encoder damaged identity, metadata or padding")
            state = bytes(cpu.mem_read(stream_base+128*c, 120) + cpu.mem_read(frame, 128) +
                          cpu.mem_read(bonds[0], 112))
            fixtures.append((c, raw, (0, 0, 0) if i < 2 else (keys, grip, trigger), state))
        live_records.append(levels)
        check(call("stop_hand", stream_base+128*c, 3, record) == 0 and
              call("button_fields", stream_base+128*c, frame, bonds[0], record) == 0xfffffffe,
              f"retired stream {c} cannot feed Quest")
        check(live(c, mask) == (0xfffffffe, paired_records[c]), f"stop retires link for side {c}")
    check(begin(42, 1, 2) == 0 and not any(serial(1)) and finish(42, states[1]) == 0 and
          begin(43, 16, 0) == 0xfffffff2 and serial(0) == serials[0][4:-1]+bytes(1),
          "right unbind clears only its own serial and blocks serial queries")
    check(paired(1, 33) == (0xfffffffa, bytes(784)) and paired(1, 42) == (0xfffffff2, bytes(784))
          and paired(0, 32) == (0, paired_records[0]), "retire only the unbound paired record")

    # The input queue may be idle for the whole suspend interval. The next
    # polling call must cancel any held action once, even with no radio data.
    cpu.mem_write(buf, struct.pack("<ii", -1, -1) + bytes(size-8))
    check(start_stream(0, 4) == 0, "open stream before suspend")
    publish(0, 0, 51)
    check(poll_stream(0, 4)[5] == 51000, "received time excludes 90 seconds of suspend")
    publish(0, 1, 52, 1)
    check(poll_stream(0, 4)[1] == 1, "held input before suspend")
    resuming = bracket(101_000, 2*sleep, 100)
    check(call("read_hand", stream_base, buf, size, 4, bonds[0], frame, resuming) == 0xfffffff7
          and struct.unpack("<4I", cpu.mem_read(frame, 16)) == (0, 0, 1, 0)
          and call("read_hand", stream_base, buf, size, 4, bonds[0], frame, resuming) == 0xfffffffe
          and not any(cpu.mem_read(frame, 128)), "idle suspend cancels held press once")
    check(call("start_hand", stream_base, buf, size, 0, 5, bonds[0], resuming) == 0 and
          call("read_hand", stream_base, buf, size, 5, bonds[0], frame, resuming) == 0xfffffff5,
          "wake skips old ring without replaying held input")
    publish(0, 2, sleep//1000 + 110, 1)
    check(call("read_hand", stream_base, buf, size, 5, bonds[0], frame, bracket(120_000, 2*sleep)) == 0
          and struct.unpack("<4I", cpu.mem_read(frame, 16)) == (0, 0, 0, 1)
          and struct.unpack("<Q", cpu.mem_read(frame+32, 8))[0] == 110000,
          "new session re-anchors boot time and suppresses held wake button")
    from vrx_discovery import discover

    inventory = discover(cpu, call, check, buf + 0x230000, replies, command, replacement)
    if inventory != paired_records:
        raise ValueError("Full discovery and independent side callbacks disagree")
    return {"emulated_checks": checks, "hardware_tested": False, "linked_to_quest": False,
            "discovery": {"stock_queries": 5, "status_combinations": 4, "start_channels": [0, 1],
                          "late_reply_discarded": True, "transport_verified": False},
            "nordic_hand_flags": hand_flags, "paired_records": inventory,
            "calibration_receiver": calibration_receiver,
            "button_fixtures": fixtures, "live_records": live_records,
            "camera_transform_max_residual": max(residuals)}, paired_packet


def stock_imu_queue(sources: Sources, packet: bytes) -> dict:
    """Exercise v74 ImuData reads up to the application callback and notification call sites."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_X8, UC_ARM64_REG_X19, UC_ARM64_REG_X21, UC_ARM64_REG_PC
    from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_SP, UC_ARM64_REG_TPIDR_EL0
    from vrx_sources import PRO, Q2

    path = "/lib64/libvrsensors-hidlwrapper.so"
    data = sources.read(PRO, "system_ext", path)
    if data != sources.read(Q2, "system_ext", path):
        raise ValueError("Review v74 IMU implementations independently")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0xaf000, 4096)
    cpu.mem_write(0xaf000, data[0xaf000:0xb0000])
    sizes = (0, 71, 72, 143, 144, 4608)
    for available in sizes:
        cpu.reg_write(UC_ARM64_REG_X8, available)
        cpu.emu_start(0xaf290, 0xaf2c0, count=12 if available >= 72 else 2)
        pc = cpu.reg_read(UC_ARM64_REG_PC)
        if available < 72:
            if pc != 0xaf298:
                raise ValueError("Short IMU packet accepted")
        elif (pc != 0xaf2c0 or cpu.reg_read(UC_ARM64_REG_X19) != available // 72
              or cpu.reg_read(UC_ARM64_REG_X21) != available // 72 * 72):
            raise ValueError("Unexpected v74 IMU queue stride")
    # The real beginRead returns at most two regions. Inspect them before the
    # callback, then continue through commitRead, stopping before EventFlag.
    obj, desc, grants, counters, ring = 0x100000, 0x101000, 0x102000, 0x103000, 0x104000
    callback, event = 0x105000, 0x106000
    cpu.mem_map(obj, 0x10000)
    cpu.reg_write(UC_ARM64_REG_TPIDR_EL0, obj + 0x7000)

    def put(ptr, *values):
        cpu.mem_write(ptr, struct.pack("<" + "Q"*len(values), *values))

    def get(ptr, count):
        return struct.unpack("<" + "Q"*count, cpu.mem_read(ptr, count*8))

    capacity = 4
    put(obj+0x10, event, 8)
    put(obj+0x70, callback)
    put(callback, callback+8)
    put(obj+0x80, desc, ring, counters, counters+8)
    put(obj+0xc0, capacity)
    put(desc, grants)
    put(grants+0x40, capacity*72)
    cases = ((0, 1), (1, 3), (3, 2), (7, 4))
    for first, count in cases:
        put(counters, first*72, (first+count)*72)
        expected = bytearray()
        for index in range(first, first+count):
            record = bytearray(packet)
            if index != first:
                for offset in (0, 8, 16):
                    ns, = struct.unpack_from("<Q", packet, offset)
                    struct.pack_into("<Q", record, offset, ns + (index-first)*1_000_000)
            cpu.mem_write(ring + index % capacity * 72, bytes(record))
            expected.extend(record)
        cpu.reg_write(UC_ARM64_REG_SP, obj+0xf000)
        cpu.reg_write(UC_ARM64_REG_X0, obj)
        cpu.emu_start(0xaf1fc, 0xaf330, count=256)
        if cpu.reg_read(UC_ARM64_REG_PC) != 0xaf330 or cpu.reg_read(UC_ARM64_REG_X0) != callback:
            raise ValueError("v74 IMU reader failed to reach callback")
        n, spans = get(cpu.reg_read(UC_ARM64_REG_X1), 2)
        if n != 2:
            raise ValueError("Invalid FMQ span count")
        observed = bytearray()
        for i in range(n):
            length, ptr = get(spans + i*16, 2)
            if length > capacity:
                raise ValueError("Oversized FMQ span")
            if length:
                observed.extend(cpu.mem_read(ptr, length*72))
        if observed != expected or get(counters, 1) != (first*72,):
            raise ValueError("Wrong IMU data or premature commit")
        cpu.emu_start(0xaf334, 0xaf370, count=32)
        if (cpu.reg_read(UC_ARM64_REG_PC) != 0xaf370 or get(counters, 2) != ((first+count)*72,)*2
                or cpu.reg_read(UC_ARM64_REG_X0) != event or cpu.reg_read(UC_ARM64_REG_X1) != 8):
            raise ValueError("Wrong FMQ commit or read notification")
    return {"consumers": [PRO, Q2], "bytes_per_event": 72, "tested_byte_counts": sizes,
            "emulated_start_and_count": cases, "actual_queue_transfer_verified": False}


def controller_fmq(sources: Sources, fixtures: list, paired_records: list[bytes], live_records: list,
                   imu_wire: bytes) -> dict:
    """Measure record boundaries and the v74 ButtonData conversion before the callback."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X8,
                                     UC_ARM64_REG_X19, UC_ARM64_REG_SP, UC_ARM64_REG_PC,
                                     UC_ARM64_REG_LR, UC_ARM64_REG_TPIDR_EL0)
    from vrx_sources import PRO, Q2

    path = "/lib64/libvrsensors-hidlwrapper.so"
    data = sources.read(PRO, "system_ext", path)
    transport = "/lib64/vendor.oculus.hardware.sensors@1.0.so"
    hal = sources.read(PRO, "system_ext", transport)
    if (data != sources.read(Q2, "system_ext", path) or hal != sources.read(Q2, "system_ext", transport)):
        raise ValueError("Review the two controller protocols independently")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x50000, 0x70000)
    cpu.mem_write(0x50000, data[0x50000:0xb8000])
    strides = {}
    for api, method, record, start, stop, stride in (
            ("ControllerProvider", "State", "PairedControllerInfo", 0x6e878, 0x6e8ac, 784),
            ("ControllerProvider", "Imu", "ControllerImuData", 0x71600, 0x71628, 96),
            ("ControllerProvider", "Input", "ButtonData", 0x73608, 0x73630, 80),
            ("ControllerProvider", "Pose", "PoseInput", 0x82a88, 0x82ab8, 152),
            ("ControllerStateProvider", "ControllerInputData", "ControllerInputData", 0x91234, 0x9125c, 96)):
        stream = "prepare" + method + "Stream"
        signature = (f"BpHw{api}{len(stream)}{stream}ERKN7android8hardware12MQDescriptor"
                     f"INS3_{len(record)}{record}E")
        if signature.encode() not in hal:
            raise ValueError("Unknown controller FMQ type: " + record)
        for size in (stride, stride*2-1, stride*2, stride*64):
            cpu.reg_write(UC_ARM64_REG_X8, size)
            cpu.emu_start(start, stop, count=32)
            if cpu.reg_read(UC_ARM64_REG_PC) != stop or cpu.reg_read(UC_ARM64_REG_X19) != size // stride:
                raise ValueError("Unexpected record size for " + record)
        strides[record] = {"provider": api, "method": stream, "wire_bytes": stride}

    # Verify the wire layout with non-semantic position tags first.
    cpu.mem_map(0x100000, 0x10000)
    start, finish, wire, output, stop = 0x100000, 0x100020, 0x101000, 0x102000, 0x105000
    for count in (1, 2, 8):
        raw, expected = bytearray(), bytearray()
        for i in range(count):
            prefix = bytes(range(i, i+40))
            masks = (1+i, 0x40, 0x80, 0xffffffff, 0x1234+i)
            suffix = bytes(range(90+i, 106+i))
            raw.extend(prefix + struct.pack("<5I", *masks) + suffix + b"\xa5"*4)
            expected.extend(prefix + struct.pack("<5Q", *(v & 127 for v in masks)) + suffix)
        end = wire + len(raw)
        cpu.mem_write(start, struct.pack("<3Q", wire, end, wire))
        cpu.mem_write(finish, struct.pack("<3Q", wire, end, end))
        cpu.mem_write(wire, bytes(raw))
        cpu.mem_write(output, bytes(800))
        for reg, value in ((UC_ARM64_REG_X0, start), (UC_ARM64_REG_X1, finish), (UC_ARM64_REG_X2, output),
                           (UC_ARM64_REG_LR, stop), (UC_ARM64_REG_SP, 0x10f000), (UC_ARM64_REG_TPIDR_EL0, 0x108000)):
            cpu.reg_write(reg, value)
        cpu.emu_start(0x74274, stop, count=2048)
        if (cpu.reg_read(UC_ARM64_REG_PC) != stop or cpu.mem_read(output, len(expected)) != expected
                or cpu.mem_read(output+768, 8) != struct.pack("<Q", count)):
            raise ValueError("Unexpected v74 controller button conversion")
    from vrx_button_path import inspect_buttons
    imu, buttons = inspect_buttons(sources, fixtures, data, paired_records, live_records, imu_wire)
    return {"records": strides, "button_callback_bytes": 96, "button_mask": 127, "button_batch_sizes": [1, 2, 8],
            "imu_consumer": imu, "buttons": buttons,
            "physical_controls_verified": False, "controller_provider_registered": False}


def stock_handedness(sources: Sources, paired_records: list[bytes]) -> dict:
    """Pass the ARM64 stream's flags through v74's paired-info conversion and slot selection."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_X0, UC_ARM64_REG_SP, UC_ARM64_REG_TPIDR_EL0
    from vrx_sources import PRO, Q2

    path = "/lib64/libcmsservice-headset.so"
    cms = sources.read(PRO, "system_ext", path)
    if (cms != sources.read(Q2, "system_ext", path) or
            hashlib.sha256(cms).hexdigest() != "3c15d24c275a14ce5de98900646d71a1ab91a93bc35ccebd923a7a52e4e36d8e"):
        raise ValueError("Review controller slot logic for this CMS version")
    # controller_fmq checks that the two wrappers are identical.
    wrapper = sources.read(PRO, "system_ext", "/lib64/libvrsensors-hidlwrapper.so")
    names = {}
    for i in range(3):
        slot, addr = struct.unpack_from("<QQ", cms, 0x1543a0 + 16*i)
        names[slot] = cms[addr:cms.index(0, addr)].decode("ascii")
    if names != {0: "Right", 1: "Left", 2: "NoHand"}:
        raise ValueError("Unexpected ControllerGlue::kSlotNames")
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    for base, image in ((0x6f000, wrapper), *((i, cms) for i in (0xa0000, 0xa5000, 0xcb000, 0xce000))):
        cpu.mem_map(base, 4096)
        cpu.mem_write(base, image[base:base+4096])
    cpu.mem_map(0x20000, 8192)
    wire, converted = 0x20000, 0x21000

    def assign(flags, info=bytes(784)):
        cpu.mem_write(wire, info)
        cpu.mem_write(wire + 0x128, struct.pack("<I", flags))
        cpu.reg_write(UC_ARM64_REG_X0 + 19, wire)
        cpu.reg_write(UC_ARM64_REG_X0 + 20, converted)
        cpu.emu_start(0x6f830, 0x6f8c0, count=48)
        if (cpu.reg_read(UC_ARM64_REG_PC) != 0x6f8c0 or
                cpu.mem_read(converted+0x128, 8) != struct.pack("<Q", flags & 0x1fffff)):
            raise ValueError("Unexpected v74 paired-controller flag conversion")
        cpu.reg_write(UC_ARM64_REG_X0, converted)
        # Stop before the external error logger on contradictory flags.
        stop = 0xa0250
        for _ in range(10):
            cpu.emu_start(stop, 0xa02a4, count=1)
            stop = cpu.reg_read(UC_ARM64_REG_PC)
            if stop in (0xa0280, 0xa02a4):
                break
        if stop == 0xa0280:
            return None
        if stop != 0xa02a4:
            raise ValueError(f"Unexpected assignSlot branch: {stop:#x}")
        return cpu.reg_read(UC_ARM64_REG_X0)

    glue, query = 0x21800, 0x21a00
    cpu.reg_write(UC_ARM64_REG_SP, 0x21f00)
    cpu.reg_write(UC_ARM64_REG_TPIDR_EL0, 0x21b00)
    slots, devices = [], []
    ids = [struct.unpack_from("<Q", info, 8)[0] for info in paired_records]
    for i, (info, key) in enumerate(zip(paired_records, ids, strict=True)):
        flags, = struct.unpack_from("<I", info, 0x128)
        slot = assign(flags, info)
        slots.append(slot)
        # RemoteDevice copies the exact 64-bit identifier from the converted record.
        device = 0x21400 + i*0x100
        devices.append(device)
        cpu.reg_write(UC_ARM64_REG_X0 + 1, converted)
        cpu.reg_write(UC_ARM64_REG_X0 + 28, device)
        cpu.emu_start(0xcb3b8, 0xcb3c0, count=2)
        if cpu.mem_read(device+8, 8) != struct.pack("<Q", key):
            raise ValueError("Controller identity changed in CMS")
        cpu.mem_write(glue + 0xa0 + slot*8, struct.pack("<Q", device))

    def lookup(key):
        # findPairedDeviceByAddr, from lock acquisition to before unlock.
        cpu.mem_write(query, struct.pack("<Q", key))
        cpu.reg_write(UC_ARM64_REG_X0 + 20, glue)
        cpu.reg_write(UC_ARM64_REG_X0 + 21, query)
        cpu.emu_start(0xa5778, 0xa57d8, count=100)
        if cpu.reg_read(UC_ARM64_REG_PC) != 0xa57d8:
            raise ValueError("Unexpected paired-device lookup")
        return cpu.reg_read(UC_ARM64_REG_X0 + 20)

    if [lookup(key) for key in ids] != devices or any(
            lookup(key ^ bit) for key in ids for bit in (1, 1 << 48, 1 << 63)):
        raise ValueError("Non-exact CMS address lookup")
    if ([names[s] for s in slots] != ["Left", "Right"] or
            any(assign(flags) != 2 for flags in (0, 16, 32, 48)) or
            any(assign(flags) is not None for flags in (64, 112))):
        raise ValueError("Incorrect v74 handedness")
    return {"wire_flag_offset": 0x128, "slot_by_receiver_channel": slots,
            "paired_address_offset": 8, "exact_lookup_bits": 64,
            "names": [names[s] for s in slots], "device_verified": False}


def compile_observation(work: Path, sources: Sources, config: dict) -> str:
    """Build a self-contained library for the VRX vendor ABI."""
    ndk.verify_local()
    cache_key = _observation_cache_key(sources, config)
    cached = _load_observation_cache(cache_key)
    if cached is not None:
        files, report = cached
        for name, value in report.get("member_sha256", {}).items():
            previous = sources.evidence.get(name)
            if previous is not None and previous != value:
                raise ValueError("Cached observation evidence mismatch: " + name)
            sources.evidence[name] = value
        dest = work / "publish"
        dest.mkdir()
        for name, data in files.items():
            (dest / name).write_bytes(data)
        return LIB
    geometry = controller_geometry(sources.read(BOARD, "vendor", "/etc/qvr/ivctrl.yaml"), config["controller"])
    profile = camera_profile(sources.read(BOARD, "vendor", "/etc/qvr/cfg/356/1/65536/trinity.txt"), config)
    for name in ("tracking", "ctrl-tracking"):
        stream = profile["streams"][name]
        if (stream["res"].split()[:2] != ["1280", "480"] or stream["rdi_frame_format"] != "raw10"
                or stream["default_frame_format"] != "y8"):
            raise ValueError("Unexpected factory stereo dimensions or encoding")
    from vrx_calibration import read_rig

    rig, summary = read_rig(sources, profile)
    (work / "factory_geometry.h").write_text(header(geometry, config), encoding="ascii")
    tools = ndk.SDK / ndk.LLVM / "bin"
    dest = work / "publish"
    dest.mkdir()
    binary = dest / LIB
    subprocess.run([tools / "clang++.exe", "--target=aarch64-linux-android30", "-std=c++17", "-O2",
                    "-Wall", "-Wextra", "-Werror", "-fno-exceptions", "-fno-rtti", "-fPIC", "-nostdlib",
                    "-shared", "-Wl,--no-undefined,-Bsymbolic-functions,-z,relro,-z,now,-soname," + LIB, "-I", work,
                    SOURCE / "vrx_observation.cpp", SOURCE / "vrx_nordic.cpp", SOURCE / "vrx_binding.cpp",
                    SOURCE / "vrx_discovery.cpp",
                    SOURCE / "vrx_buttons.cpp", SOURCE / "vrx_rig.cpp", SOURCE / "vrx_imu.cpp",
                    "-o", binary], check=True, cwd=work)
    exports = subprocess.check_output([tools / "llvm-nm.exe", "-D", "--defined-only", binary], text=True)
    implementation = sources.read(BOARD, "vendor", PRODUCER)
    ranges = stock_input_ranges(sources)
    command = sources.read(BOARD, "vendor", COMMAND)
    replies, receiver_clock, spi = receiver_replies(sources, command)
    report, packet = smoke(binary, exports, geometry, implementation, rig,
                           sources.read(BOARD, "system_ext", EVENT_READER), ranges, replies, command)
    report["receiver_clock"] = receiver_clock
    report["discovery"]["kernel"] = spi
    report["input_ranges"] = ranges
    report["calibration"] = summary
    report["imu_reader"] = stock_imu_queue(sources, packet)
    from vrx_queue import exercise_queue

    fixtures = report.pop("button_fixtures")
    paired_records = report.pop("paired_records")
    from vrx_controller_factory import exercise_factory, prepare_factory

    cases, optics = prepare_factory(sources, geometry, paired_records, report.pop("calibration_receiver"))
    controls = b"".join(case[2] for case in cases if case[1] == "vrx_geometry")
    queue, imu_wire, responses = exercise_queue(work, sources, binary, fixtures, replies, command, controls)
    report["controller_reader"] = controller_fmq(sources, fixtures, paired_records, report.pop("live_records"),
                                                 imu_wire)
    report["controller_reader"]["queue"] = queue
    report["controller_reader"]["handedness"] = stock_handedness(sources, paired_records)

    rates = report["controller_reader"]["buttons"]["factory_calibration_request"]["descriptor_hz"]
    report["controller_reader"]["factory"] = exercise_factory(
        work, sources, geometry, cases, optics, rates["empty"], responses)

    report["stock_binding_cache"] = cached_bond_evidence(command)
    report["bond_reader"] = check_bond_reader(fresh_bond_reader(command))
    from vrx_camera_observe import compile_camera_observe, digest as camera_digest, inspect_client
    camera_data = compile_camera_observe(work, sources)
    report["camera_observer"] = {
        "binary": "vrx-camera-observe",
        "bytes": len(camera_data),
        "sha256": camera_digest(camera_data),
        "client_library": inspect_client(sources),
        "device_access": False,
        "launched_on_device": False,
    }
    report.update(sources.report(), sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                  compiler=ndk.NDK, controller_firmware=config["controller"]["firmware"])
    (dest / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    _store_observation_cache(cache_key, dest)
    return LIB
