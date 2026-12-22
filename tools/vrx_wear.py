"""Build the tracker-facing v74 wear sensor against the original platform ABI."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile

from vrx_ext4 import attrs
from vrx_native import SOURCE, ndk
from vrx_sources import PRO, Sources
from vrx_hidl import headers, check_dispatch

NAME = "vrx-wear"
PACKAGE = "vendor.oculus.hardware.sensors_java"
TRANSPORT = PACKAGE + "@1.0.so"
MANIFEST = "/etc/vintf/manifest/" + PACKAGE + "@1.0-service.xml"
LABEL = b"u:object_r:vrx_wear_exec:s0"
WEAR_METHODS = (("registerPowerstateCallback", 0x11210), ("unregisterPowerstateCallback", 0x1158c),
                ("isMounted", 0x116cc), ("setBackoff", 0x11850), ("setEnabled", 0x119dc))


def compile_service(work: Path, sources: Sources) -> tuple[bytes, dict]:
    ndk.verify_local()
    tools = ndk.SDK / ndk.LLVM / "bin"
    includes = headers(sources, work)
    for name in ("libhidlbase.so", "libutils.so", "libcutils.so", "libc++.so", "libsensor.so"):
        (work / name).write_bytes(sources.read(PRO, "system", "/system/lib64/" + name))
    transport = sources.read(PRO, "system_ext", "/lib64/" + TRANSPORT)
    (work / TRANSPORT).write_bytes(transport)
    binary = work / NAME
    args = [tools / "clang++.exe", "--target=aarch64-linux-android32", "-std=c++20", "-O2",
            "-Wall", "-Wextra", "-Werror", "-fno-rtti", "-nostdinc++", "-nostdlib++",
            "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H", "-fPIE", "-pie",
            "-Wl,--no-undefined,-z,relro,-z,now,--pack-dyn-relocs=none", *includes,
            "-L.", SOURCE / "vrx_wear.cpp", "-l:" + TRANSPORT, "-lhidlbase", "-lutils",
            "-lcutils", "-l:libc++.so", "-llog", "-landroid", "-lsensor", "-o", binary]
    subprocess.run(args, cwd=work, check=True, timeout=300, env=dict(os.environ, TMP=str(work), TEMP=str(work)))
    return binary.read_bytes(), check_dispatch(tools, binary, transport, "WearService", WEAR_METHODS)


def install_service(fs, sources: Sources) -> dict:
    with tempfile.TemporaryDirectory(dir=fs.work, prefix="wear-") as temp:
        data, slots = compile_service(Path(temp), sources)
    program = attrs(fs.volume.inode_at("/bin/trackingservice"))
    rc = attrs(fs.volume.inode_at("/etc/init/trackingservice.rc"))
    fs.write("/bin/" + NAME, data, (*program[:3], LABEL + b"\0"))
    fs.write("/etc/init/" + NAME + ".rc", (SOURCE / (NAME + ".rc")).read_bytes(), rc)
    return {"v74_dispatch_slots": slots, "wake_up_sensor_verified": False, "service_registered_verified": False}


def install_manifest(fs, sources: Sources) -> None:
    metadata = attrs(fs.volume.inode_at("/etc/vintf/manifest/power.xml"))
    fs.write(MANIFEST, sources.read(PRO, "odm", MANIFEST), metadata)
