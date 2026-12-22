"""Exercise Quest 2's factory calibration reader in a private Android ARM64 process."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import re
import struct
import subprocess

import stage_android_sdk as ndk
from vrx_abi import needed
from vrx_constellation import DECODERS, reference_profiles
from unicorn import UC_HOOK_CODE
from unicorn.arm64_const import UC_ARM64_REG_SP, UC_ARM64_REG_X0
from vrx_android_libs import apex_members, bionic
from vrx_guest import File, Guest
from vrx_ring_model import reference_ring
from vrx_sources import PRO, Q2, Sources, factory

PROGRAM = "/system/bin/vrx-factory-probe"
LIBRARY = "/lib64/libtrackingengines.so"
LED = struct.Struct("<8fi")


def libraries(sources: Sources, engine: bytes) -> dict[str, bytes]:
    """Flat guest search path for offline execution only. No host or device libraries."""
    files = {"/system" + LIBRARY: engine}
    files.update(bionic(sources))
    icu = ("/lib64/libicu.so", "/lib64/libandroidicu.so", "/lib64/libicui18n.so", "/lib64/libicuuc.so")
    files.update(apex_members(sources, "i18n", "/system", icu))
    seen = {Path(path).name for path in files}
    pending = list(files.values())
    while pending:
        for name in needed(pending.pop()):
            if name in seen:
                continue
            if not re.fullmatch(r"[A-Za-z0-9_.+@-]+\.so", name):
                raise ValueError("Unexpected engine dependency")
            ext = name in {"libosutils.so", "libsurfaceforge.so"}
            path = "/lib64/" + name
            lib = sources.read(PRO, "system_ext" if ext else "system", path if ext else "/system" + path)
            files["/system" + path] = lib
            pending.append(lib)
            seen.add(name)
    return files


class FactoryGuest(Guest):
    """Observe the selected device type, parser entry and result before the stock destructor."""

    def __init__(self, files: dict[str, bytes]):
        super().__init__(files, PROGRAM)
        self.base = None
        self.events = []
        self.records = []

    def syscall(self, number, a, b, c, d, e, f):
        if number != 64 or a != 4:
            return super().syscall(number, a, b, c, d, e, f)
        if c != 8 or self.base is not None:
            raise ValueError("Unexpected engine load notification")
        self.base, = struct.unpack("<Q", self.u.mem_read(b, 8))
        for offset in (0xb91c04, 0x23c8220, 0xb917a8):
            pc = self.base + offset
            self.u.hook_add(UC_HOOK_CODE, self.capture, offset, begin=pc, end=pc)
        return 8

    def capture(self, uc, pc, size, offset):
        result = uc.reg_read(UC_ARM64_REG_X0)
        if offset == 0xb91c04:
            self.events.append(result)
        elif offset == 0x23c8220:
            self.events.append("parser")
        else:
            if self.events != [3, "parser"]:
                raise ValueError("Expected one JEDI parser invocation per matching address")
            self.events.clear()
            obj = uc.mem_read(uc.reg_read(UC_ARM64_REG_SP), 0x2b0)
            begin, end, cap = struct.unpack_from("<QQQ", obj, 0x48)
            lenses, = struct.unpack_from("<Q", obj, 0x70)
            if not 0 < begin <= end <= cap or end - begin > 15 * LED.size or (end - begin) % LED.size:
                raise ValueError("Invalid decoded point vector")
            data = bytes(uc.mem_read(begin, end - begin)) if end > begin else b""
            self.records.append((result & 1, lenses, data))


def samples(engine: bytes, rings: dict, paired: list[bytes], receiver: bytes):
    """Vary only the geometry. Neither the CAD controls nor their coefficients leave this guest."""
    descriptions = reference_profiles(engine, Q2)
    for side, hand in enumerate(("Left", "Right")):
        address, = struct.unpack_from("<Q", paired[side], 8)
        request, = struct.unpack_from("<Q", receiver, 32 * side)
        start = int(descriptions[hand]["profile_offset"], 16)
        raw = engine[start:engine.index(0, start)]
        doc = json.loads(raw, object_pairs_hook=factory.unique_fields)
        obj = doc["TrackedObject"]
        points = obj["ModelPoints"]
        tail = points["Point0"][6:]
        lens = obj["Lensing"]["Model0"]
        if tail[2] != 0 or lens[0] != 4 or len(lens) != 5:
            raise ValueError("Unexpected JEDI optics control")

        def packet(size: int) -> bytes:
            return struct.pack("<IIQ", size, side, address)

        stock = b"".join(LED.pack(*points[f"Point{i}"]) for i in range(15))
        yield hand, "stock", packet(len(raw)) + raw, True, stock

        ring = rings[hand]
        leds = [(*pos, *normal, *tail) for pos, normal in zip(ring["leds_pos"], ring["leds_normal"], strict=True)]
        if len(leds) != 14:
            raise ValueError("Expected a complete S1154 ring")
        records = b"".join(LED.pack(*row) for row in leds)
        control = struct.pack("<QQ16s33d", address, request, paired[side][24:40], *obj["AccCalibration"],
                              *obj["GyroCalibration"], *obj["ImuPosition"], *lens[1:], *tail[:2])
        yield hand, "vrx_geometry", packet(0) + receiver + control, True, records

        # Produce deliberately malformed controls outside the headset serializer.
        obj["ModelPoints"] = {f"Point{i}": list(row) for i, row in enumerate(leds)}
        for field in ("AccCalibration", "GyroCalibration", "ImuPosition", "Lensing", "ModelPoints",
                      "short_point", "gap", "empty"):
            other = copy.deepcopy(obj)
            valid = False
            expected = b""
            if field == "short_point":
                other["ModelPoints"]["Point5"].pop()
                expected = records[:5 * LED.size]
            elif field == "gap":
                del other["ModelPoints"]["Point5"]
                valid = True
                expected = records[:5 * LED.size] + records[6 * LED.size:]
            elif field == "empty":
                other["ModelPoints"] = {}
            else:
                del other[field]
                if field == "Lensing":
                    expected = records
            payload = json.dumps({"TrackedObject": other}, allow_nan=False, separators=(",", ":")).encode()
            yield hand, field, packet(len(payload)) + payload, valid, expected


def prepare_factory(sources: Sources, geometry: dict, paired: list[bytes], receiver: bytes):
    engine = sources.read(Q2, "system_ext", LIBRARY)
    if hashlib.sha256(engine).hexdigest() != DECODERS[Q2].sha256:
        raise ValueError("Unexpected Quest 2 calibration entry points")
    service = sources.read(Q2, "odm", "/bin/hw/vendor.oculus.hardware.sensors@1.0-service")
    # Native handler, then the v74 HIDL wrapper. Both data paths and both
    # empty paths use zero for bytes 0..1, irrespective of the cache policy.
    checks = {
        0x115b58: struct.pack("<Q", 0xa140c),
        0x118a40: struct.pack("<Q", 0xe3b8c),
        0xa1560: bytes.fromhex("7f0200797f7e01a97f0600f9"),
        0xa176c: bytes.fromhex("7f860078e003803de80b00f9"),
        0xa18f0: bytes.fromhex("7f860078a1ffff17"),
        0xa1968: bytes.fromhex("7f0200797f7e01a97f0600f9"),
        0xe3c14: bytes.fromhex("e8034079e983009136210091e1220091e8430079"),
    }
    if any(service[pos:pos+len(code)] != code for pos, code in checks.items()):
        raise ValueError("Recheck v74 calibration response layout")
    rings, optics = reference_ring(sources, geometry)
    cases = list(samples(engine, rings, paired, receiver))
    return cases, optics


def exercise_factory(work: Path, sources: Sources, geometry: dict, cases: list, optics: dict,
                     rate: float, responses: list[bytes]) -> dict:
    # Only bytes returned through the production HIDL callback enter the
    # engine's two VRX cases. Test matrices and lenses stay in memory.
    engine = sources.read(Q2, "system_ext", LIBRARY)
    binary = work / Path(PROGRAM).name
    subprocess.run([ndk.SDK / ndk.LLVM / "bin/clang++.exe", "--target=aarch64-linux-android30",
                    "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O2", "-fPIE", "-pie",
                    "-fno-exceptions", "-fno-rtti", "-nostdlib++",
                    Path(__file__).with_name("vrx_factory_probe.cpp"), "-ldl", "-lm", "-o", binary], check=True, cwd=work,
                   env=dict(os.environ, TMP=str(work), TEMP=str(work)))
    files = libraries(sources, engine)
    files[PROGRAM] = binary.read_bytes()
    guest = FactoryGuest(files)
    serialized = []
    for side, name, packet, _, _ in cases:
        if name == "vrx_geometry":
            body = responses[("Left", "Right").index(side)]
            packet = struct.pack("<I", len(body)) + packet[4:16] + body
        serialized.append(packet[:16] + struct.pack("<d", rate) + packet[16:])
    guest.fd[3] = File("/cases", b"".join(serialized))
    status = guest.run([])
    if status or guest.events or len(guest.records) != len(cases) or guest.fd[3].pos != len(guest.fd[3].data):
        raise ValueError(f"Incomplete v74 calibration run: status {status}, records {len(guest.records)}")
    answers = struct.unpack(f"<{len(cases)}I", guest.fd[1].data)
    results = {"Left": {}, "Right": {}}
    max_error = 0.0
    for case, result, answer in zip(cases, guest.records, answers, strict=True):
        side, name, _, valid, expected = case
        ok, lenses, data = result
        if ok != valid or answer != valid or lenses != int(valid) or len(data) != len(expected):
            raise ValueError(f"{side} {name}: engine returned {ok}/{answer}, lenses {lenses}, "
                             f"{len(data)//LED.size} records")
        if name == "vrx_geometry":
            for i in range(0, len(data), LED.size):
                actual = LED.unpack_from(data, i)
                original = LED.unpack_from(expected, i)
                if actual[:3] != original[:3] or actual[6:] != original[6:]:
                    raise ValueError(f"{side} position, LED order or optics changed")
                for a, b in zip(actual[3:6], original[3:6]):
                    if not abs(a - b) <= 1e-6:
                        raise ValueError(f"{side} emitter {i//LED.size} differs from S1154")
                    max_error = max(max_error, abs(a - b))
        elif data != expected:
            raise ValueError(f"{side} {name}: unexpected point data")
        results[side][name] = {"accepted": valid, "points_before_destroy": len(data)//LED.size}
    return {"engine": Q2, "entry": "0xb91690", "parser": "0x23c8220", "device_variant": 3,
            "runtime": PRO, "flat_guest": True, "mismatched_address_rejections": len(cases),
            "descriptor_hz": rate, "s1154_config_hz": geometry["imu_hz_configured"],
            "hardware_rate_verified": False,
            "s1154": optics, "max_normal_component_error": max_error,
            "imu_lens_and_thresholds": "Quest 2 CAD controls only",
            "callback_bytes": [len(body) for body in responses], "stale_cache_rejected": True,
            "calibration_published": False, "tracking_verified": False, "results": results}
