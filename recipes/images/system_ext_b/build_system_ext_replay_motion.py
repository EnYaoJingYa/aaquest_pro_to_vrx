"""Compile the V283 controller and V288 IMU for the historical SYSTEM_EXT write sequence."""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src"
sys.path[:0] = [str(SRC / "system_ext/native_services"), str(ROOT / "toolchain/local/python-ext4")]
import build_system_ext_native as native
from ext4 import Volume

SPEC = importlib.util.spec_from_file_location("imu_source_recipe", SRC / "system_recovery/imu_library/build_imu_library.py")
imu = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(imu)

# Original __FILE__ diagnostics in the verified V283 FMQ and V288 AIDL/FMQ builds.
# Compiler substitutions only. Neither directory is accessed.
OLD_ROOT = r"E:\Gao_Ji\ThinkReality_VRX\analysis_quest\rom_v74_vrx"
FMQ = OLD_ROOT + r"\tmptt8bvef5"
PACING = OLD_ROOT + r"\offline_vrx_imu_pacing_v288\compile_7n6c1gby"

LOCKS = {
    "V283": ("controller_replay", "cd3c7e6fb866352e16d96913bd5b3f2a0e3798db98b89315c4e609e6c0ae4358"),
    "V288": ("imu_replay", "bfe2a63046f6eeaaac2f41833db2358d2576daf2a110a4e49f9ceec7ed082b84"),
}
TARGETS = {
    "V283": "ee723f314ee8c57de59b31c132f58a23e06b5456be96b980f5bfb587b4dee461",
    "V288": "d445f38b2eac9bf030a5f5ba53b58fee6e0ad97b16e4374482cd997469744b02",
}


def sources(version: str) -> tuple[dict[str, bytes], dict[str, str]]:
    folder, pin = LOCKS[version]
    path = SRC / "system_ext" / folder / "sources.lock.json"
    native.verify(path, pin)
    lock = json.loads(path.read_text("utf-8"))
    result = {}
    for name, record in lock["sources"].items():
        source = (SRC / record["path"]).resolve(strict=True)
        if not source.is_relative_to(SRC) or source.name != name or source.suffix not in (".cpp", ".h"):
            raise ValueError("Invalid historical source path")
        data = source.read_bytes()
        if sha256(data).hexdigest() != record["sha256"]:
            raise ValueError("Source changed: " + name)
        result[name] = data
    if version == "V283":
        # vrx_meta_imu.h also includes these three headers indirectly.
        shared, _ = sources("V288")
        for name in ("vrx_android_imu.h", "vrx_meta_imu_packet.h", "vrx_sensor_time.h"):
            result[name] = shared[name]
    if version == "V288":
        # The IMU receipt omits this transitive include. Use the V286 QVR declaration.
        header = SRC / "system_ext/camera_replay/vrx_qvr_camera.h"
        lock_path = header.with_name("sources.lock.json")
        native.verify(lock_path, "5c45b610564e71a065391dc672cfa5a6d3486764543ca794d3c6a8846ddf9fb8")
        native.verify(header, json.loads(lock_path.read_text("utf-8"))["sources"][header.name]["sha256"])
        result[header.name] = header.read_bytes()
    return result, lock.get("aidl", {})


def controller(sdk: Path, work: Path) -> bytes:
    """Link the five V283 translation units with the factory platform and GSI dependencies."""
    files, _ = sources("V283")
    src = work / "source"
    src.mkdir()
    for name, data in files.items():
        (src / name).write_bytes(data)
    for name, pin in native.TOOLS.items():
        native.verify(sdk / native.CLANG / name, pin)
    native.verify(imu.AOSP_ARCHIVE, imu.AOSP_SHA)
    native.verify(imu.VNDK_APEX, imu.VNDK_SHA)
    native.extract_headers(imu.AOSP_ARCHIVE, work)
    with ZipFile(imu.VNDK_APEX) as archive:
        vndk = Volume(io.BufferedReader(io.BytesIO(archive.read("apex_payload.img"))))
        for name in ("libhidlbase.so", "libbase.so", "libcutils.so", "libutils.so", "libc++.so"):
            (work / name).write_bytes(vndk.inode_at("/lib64/" + name).open().read())
    system = native.BLOBS / "quest_pro_v74/partitions/quest_system.img"
    native.verify(system, "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf")
    for name in ("libhidltransport.so", "liblog.so", "libfmq.so"):
        (work / name).write_bytes(native.member(system, "/system/lib64/" + name))
    includes = [arg for d in native.HEADERS + native.IAD_HEADERS for arg in ("-isystem", str(work / d))]
    units = ("vrx_controller_unavailable.cpp", "vrx_controller_paired.cpp", "vrx_controller_nordic_query.cpp",
             "vrx_controller_state_stream.cpp", "vrx_meta_fmq_signal.cpp")
    exe = work / "vrx-controller-scaffold"
    cmd = [sdk / native.CLANG / "clang++.exe", "--target=aarch64-linux-android32", "-std=c++20", "-O2",
           "-Wall", "-Wextra", "-Werror", "-fno-rtti", "-nostdinc++", "-nostdlib++",
           "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H", f"-ffile-prefix-map={work}={FMQ}",
           *includes, "-L.", *(src / n for n in units),
           "-lfmq", "-lhidltransport", "-lhidlbase", "-lbase", "-lcutils", "-lutils", "-l:libc++.so",
           "-llog", "-Wl,--strip-all", "-Wl,--no-undefined", "-o", exe]
    subprocess.run(cmd, check=True, cwd=work, env=dict(os.environ, TEMP=str(work), TMP=str(work)), timeout=300)
    return exe.read_bytes()


def sensor(sdk: Path, work: Path) -> bytes:
    """Apply the seven-source build including the AIDL generated from the locked V1 interfaces."""
    native_sources, aidl_pins = sources("V288")
    if set(native_sources) != set(imu.TRANSLATION_UNITS + imu.LOCAL_HEADERS):
        raise ValueError("Wrong source inventory")
    for name, pin in imu.TOOL_PINS.items():
        imu.verify_file(sdk / name, pin)
    imu.verify_file(imu.AOSP_ARCHIVE, imu.AOSP_SHA)
    imu.verify_file(imu.VNDK_APEX, imu.VNDK_SHA)
    libraries, _ = imu.read_stock_libraries()
    package = work / "aidl" / imu.PACKAGE_PATH
    stage, src, temp = (work / d for d in ("staging", "src", "tmp"))
    for folder in (package, stage, src, temp):
        folder.mkdir(parents=True)
    for name in imu.AIDL_FILES:
        path = imu.HERE / "aidl" / imu.PACKAGE_PATH / name
        imu.verify_file(path, aidl_pins[name])
        (package / name).write_bytes(path.read_bytes())
    for files, folder in ((native_sources, src), (libraries, stage)):
        for name, content in files.items():
            (folder / name).write_bytes(content)
    imu.stage_headers(stage)
    headers, generated = imu.generate_aidl(sdk, stage, package, temp)
    binary = work / imu.SONAME
    command = imu.shared_command(sdk, stage, src, headers, generated, binary)
    command = [str(arg).replace("=/vrx-build", "=" + PACING) if str(arg).startswith("-ffile-prefix-map=")
               else arg for arg in command]
    imu.run_tool(command, stage, temp, "V288 IMU")
    return binary.read_bytes()


def build(version: str, sdk: Path) -> bytes:
    recipe = {"V283": controller, "V288": sensor}[version]
    with tempfile.TemporaryDirectory(dir=ROOT / "out") as folder:
        data = recipe(sdk, Path(folder))
    actual = sha256(data).hexdigest()
    if actual != TARGETS[version]:
        raise ValueError(f"{version} mismatch: {len(data)} bytes, {actual}")
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", required=True, type=Path)
    parser.add_argument("--version", choices=list(TARGETS))
    args = parser.parse_args()
    for version in ([args.version] if args.version else list(TARGETS)):
        data = build(version, args.sdk_root.resolve())
        print(json.dumps({"version": version, "bytes": len(data), "sha256": sha256(data).hexdigest()}))


if __name__ == "__main__":
    main()
