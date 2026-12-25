"""Platform headers and native interface validation shared by the v74 services."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import struct
import subprocess
import tarfile

from vrx_sources import Sources, VNDK_HEADERS

HEADERS = (
    "external/libcxx/include",
    "out/soong/.intermediates/system/libhidl/transport/base/1.0/android.hidl.base@1.0_genc++_headers/gen",
    "out/soong/.intermediates/system/libhidl/transport/manager/1.0/android.hidl.manager@1.0_genc++_headers/gen",
    "system/core/libcutils/include",
    "system/core/libutils/include",
    "system/libbase/include",
    "system/libfmq/base",
    "system/libfmq/include",
    "system/core/libsystem/include",
    "hardware/libhardware/include",
    "system/libhidl/base/include",
    "system/libhidl/transport/include",
    "system/libhwbinder/include",
    "system/media/camera/include",
    "system/logging/liblog/include_vndk",
)

KEYSTORE_HEADERS = (
    "frameworks/native/libs/binder/ndk/include_platform",
    "out/soong/.intermediates/system/hardware/interfaces/keystore2/"
    "aidl/android.system.keystore2-V1-ndk_platform-source/gen/include",
    "out/soong/.intermediates/hardware/interfaces/security/keymint/"
    "aidl/android.hardware.security.keymint-V1-ndk_platform-source/gen/include",
)


def headers(sources: Sources, work: Path, extra: tuple[str, ...] = ()) -> list[str]:
    """Stage just the HIDL and platform headers inside the build directory."""
    selected = HEADERS + extra
    prefixes = tuple(path + "/" for path in selected)
    with tarfile.open(sources.source(VNDK_HEADERS), "r:gz") as archive:
        for member in archive:
            if not member.isfile() or not member.name.startswith(prefixes):
                continue
            path = (work / member.name).resolve()
            if not path.is_relative_to(work) or ":" in member.name or "\\" in member.name or ".." in Path(member.name).parts:
                raise ValueError("Invalid header location")
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst)
    # All callers compile in work. FMQ includes __FILE__ in its error paths:
    # keep the header name useful without embedding a private staging path.
    return [arg for path in selected for arg in ("-isystem", path)]


def check_dispatch(tools: Path, binary: Path, transport: bytes, service: str, methods: tuple) -> dict:
    """Compare the compiled service vtable with actual v74 Binder dispatch instructions."""
    names = subprocess.check_output([tools / "llvm-nm.exe", "-nC", binary], text=True)
    relocs = subprocess.check_output([tools / "llvm-readelf.exe", "-r", binary], text=True)
    targets = {int(a, 16): int(b, 16) for a, b in re.findall(
        r"(?m)^([0-9a-f]+)\s+[0-9a-f]+\s+R_AARCH64_RELATIVE\s+([0-9a-f]+)$", relocs)}
    owner = r"\(anonymous namespace\)::" + re.escape(service)
    vtable, = re.findall(r"(?m)^([0-9a-f]+) d vtable for " + owner + "$", names)
    address_point = int(vtable, 16) + 24
    slots = {}
    for method, offset in methods:
        instruction, = struct.unpack_from("<I", transport, offset)
        if instruction & 0xffc003ff != 0xf9400109:
            raise ValueError("Unexpected v74 binder dispatch instruction")
        slot = ((instruction >> 10) & 0xfff) * 8
        addr, = re.findall(r"(?m)^([0-9a-f]+) t " + owner + "::" + method + r"\(", names)
        if targets.get(address_point + slot) != int(addr, 16):
            raise ValueError("HIDL dispatch mismatch: " + method)
        slots[method] = slot
    return slots
