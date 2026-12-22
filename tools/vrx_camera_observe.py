"""Compile the manual, read-only S1154 QVR camera observer."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import struct
import subprocess

import stage_android_sdk as ndk

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src/hardware"
NAME = "vrx-camera-observe"


def compile_camera_observe(work: Path, sources=None) -> bytes:
    """Build an ARM64 observer that dynamically loads the locked QVR client."""
    del sources  # The client is loaded from the target vendor namespace at runtime.
    ndk.verify_local()
    tools = ndk.SDK / ndk.LLVM / "bin"
    binary = work / NAME
    subprocess.run(
        [
            tools / "clang++.exe",
            "--target=aarch64-linux-android30",
            "-std=c++20",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fno-exceptions",
            "-fno-rtti",
            "-nostdlib++",
            "-fPIE",
            "-pie",
            "-Wl,--no-undefined,-z,relro,-z,now",
            SOURCE / "vrx_qvr_camera.cpp",
            SOURCE / "vrx_qvr_observe.cpp",
            "-ldl",
            "-o",
            binary,
        ],
        check=True,
        cwd=work,
        timeout=300,
        env=dict(os.environ, TMP=str(work), TEMP=str(work)),
    )
    data = binary.read_bytes()
    if (data[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", data, 18)[0] != 183):
        raise ValueError("Camera observer is not AArch64 ELF")
    return data


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def inspect_client(sources) -> dict:
    """Verify the locked S1154 vendor library exports the two runtime factories."""
    from vrx_abi import symbols
    from vrx_sources import BOARD

    path = "/lib64/libqvrcamera_client.qti.so"
    data = sources.read(BOARD, "vendor", path)
    _, exports = symbols(data)
    required = {"getQvrCameraClientInstance", "getQvrCameraDeviceInstance"}
    if not required.issubset(exports):
        raise ValueError("Locked S1154 QVR camera client factories changed")
    return {
        "path": path,
        "bytes": len(data),
        "sha256": digest(data),
        "factory_exports": sorted(required),
        "runtime_loaded": False,
    }
