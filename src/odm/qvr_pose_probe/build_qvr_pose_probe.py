"""Rebuild the final ODM QVR pose/camera helper from checked-in C++ sources.

The factory calibration headers are generated from the pinned original VRX
persist image.  The resulting helper is compiled for Android API 32 and checked
against the exact B-slot ODM member identity.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from xml.etree import ElementTree


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
# The NDK's binder_auto_utils.h embeds __FILE__ in assertion diagnostics.
# Reproduce the original diagnostic text without reading the old SDK path.
SDK_DIAGNOSTIC_PREFIX = "E:/Gao_Ji/Ni_Xiang/android-sdk"
PERSIST_SHA = "163d60cc37470d5d2a8969fd17f8e7a06a0fb9c74b48863a9e3f42d87ee49c5b"
PERSIST_BYTES = 33_554_432
FACTORY_CONFIG_SHA = "32083a4105dbd6fd5fdb29aad997da9773c0756c7405b212085b2c822344cb29"
FACTORY_CAMERA_SHA = "bb8aa96a892541990168866808c95fdd8aaa17930d2876501d6953283b6ada3f"
TARGET_BYTES = 682_432
TARGET_SHA = "0d8099f3a46042f1f602cd518b058a95d62756576c86bab4545e6f8dcde18c70"

SOURCE_SHA = {
    "vrx_qvr_pose_probe.cpp": "6c8ca93f397a807364b0fd663f79bd94a11123ad8e972964b491db011428bfd8",
    "vrx_qvr_camera.cpp": "eb4e651a0cca3104564ec32e63eca7131b1b72eb23a43c72631907d2c5e7fb38",
    "vrx_qvr_camera.h": "88211d1f6d7b16639f37d59215c3ad77d59d84dccb5142b799c28bb2a1f64f29",
    "vrx_android_imu.h": "abe8d93571fbdfae691bec0d2bfe2f9f3bdd251505b3922771cc629b7a26e9de",
    "vrx_sensor_time.h": "15cf4016aa7442fc50fe0037bf6f0a1c8c03522621e9ba3806efa0eea994f1a4",
    "vrx_meta_imu.h": "7ee2f548d907e06ffbabab2fb702f11fe2b5417ee869af4f4657139a4efc38b3",
    "vrx_qvr_head.cpp": "9895c3be4bbd4d536d0aa46b2cfe12da636fbd9ce8f77be0b34089aa1079f904",
    "vrx_qvr_head.h": "34e7dc195c466b658d9ec35f1b0601f602420374198785fbb010839acc90f424",
    "vrx_tracking_session.h": "4c2f82d4f8b1a942f0b0b74a7ed2f7ab9a63873e7cdd2442818d3c5d024ed54a",
    "vrx_quest_head_region.h": "46353d094b9c02c209377bb08d95afec375e1e2f1a028f85ce13b3cd3164b846",
    "vrx_headtracker_broker.cpp": "d915ad2906b8e2d3753fe00169441e2334755d1d360fc27b4d73f8921bf266b0",
    "vrx_headtracker_broker.h": "2f4cdef80e29060a38c1d2a40e2eee1e969e5e1da9a3f43c88fc05fc5812c8e0",
    "vrx_space_bridge.cpp": "df9d9288e1e511bb448c7183c12f8cfd0b814cc1e806877576f713718af1e6bf",
    "vrx_space_bridge.h": "79629a3c4961b8d03fe0cda43a52b3cb4993b85c2f078f1878b6b85a5305dfcc",
}
OPENXR_SHA = {
    "include/openxr/LICENSE": "4061d44f5ebb6f613021f78068da47549133009f84ce5d42646325a3e3fce206",
    "include/openxr/openxr.h": "2277c9426c1874e44b0fa0629381356204cf24b28707d1d023301f7d05955b8d",
    "include/openxr/openxr_platform.h": "150939f39aaf1159e9f59ab53b5d5863c08d5777efa13820b5cbcd3562eb068d",
    "include/openxr/openxr_platform_defines.h": "7dc30ad27f1082a71f84f5f5adf10762558fc9fe57fdc7628d796d22be3b0dbe",
}
TOOLS = {
    "clang++.exe": "b6845879b76d45704bb805178b358f41c1d8562f1f8603256700e752869bceab",
    "llvm-readelf.exe": "cf388203d30c2b5aa5cb3b274d128ed76c54aeb6f075ab3c3431897abcaf8da3",
    "ld.lld.exe": "f6ac5b7aabb1798955fefe126b1604c949c0d8c135741e3a7cbf06e1b37cfb51",
}
NEEDED = ["libbinder_ndk.so", "libdl.so", "liblog.so", "libm.so", "libc.so"]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def verify_source_tree() -> None:
    for relative, expected in {**SOURCE_SHA, **OPENXR_SHA}.items():
        path = HERE / relative
        require(path.is_file(), f"Missing source file: {relative}")
        require(file_sha(path) == expected, f"Source hash mismatch: {relative}")


def read_persist_member(volume, path: str, expected: str) -> tuple[bytes, int]:
    inode = volume.inode_at(path)
    mode = int(getattr(inode.i_mode, "value", inode.i_mode))
    require(stat.S_ISREG(mode), f"Persist member is not a regular file: {path}")
    data = inode.open().read()
    require(digest(data) == expected, f"Persist calibration hash mismatch: {path}")
    mtime = int(getattr(inode.i_mtime, "value", inode.i_mtime))
    return data, mtime


def stage_calibrations(persist: Path, staging: Path, ext4_module: Path) -> None:
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ext4_module))
    from ext4 import Volume

    with persist.open("rb") as stream:
        volume = Volume(stream, offset=0)
        config_bytes, _ = read_persist_member(volume, "/slam/xr_device_config.json", FACTORY_CONFIG_SHA)
        camera_bytes, camera_mtime = read_persist_member(
            volume, "/slam/device_calibration.xml", FACTORY_CAMERA_SHA
        )

    config = json.loads(config_bytes)
    sensor = config["sensor"]
    if sensor.get("imu2DisplayTransform") is not None:
        raise ValueError("The verified calibration uses a different tracking path")
    for field in ("sensorOrientationCorrect", "sensorHeadOffset"):
        if len(sensor[field]) != 3 or not all(math.isfinite(v) for v in sensor[field]):
            raise ValueError(f"Invalid factory tracking calibration: {field}")

    def floats(values: list[float]) -> str:
        return ", ".join(f"{float(value)!r}f" for value in values)

    angles = floats(sensor["sensorOrientationCorrect"])
    offset = floats(sensor["sensorHeadOffset"])
    minimum = floats([sensor["minPoseQuality"]])
    (staging / "vrx_qvr_factory_calibration.h").write_text(
        "#pragma once\nnamespace vrx {\n"
        f"inline constexpr QvrHeadCalibration factory_head_calibration{{{{{angles}}}, "
        f"{{{offset}}}, {minimum}}};\n"
        "}  // namespace vrx\n",
        encoding="ascii",
    )

    def vector(value: str, count: int) -> list[float]:
        values = [float(component) for component in value.split()]
        if len(values) != count or not all(math.isfinite(v) for v in values):
            raise ValueError("Invalid factory camera calibration vector")
        return values

    def initializer(values: list[float]) -> str:
        return "{" + ", ".join(map(repr, values)) + "}"

    root = ElementTree.fromstring(camera_bytes)
    rig_serial = root.get("deviceUID", "")
    if (
        not rig_serial.isascii()
        or not rig_serial.isdecimal()
        or config.get("serialNumber") != rig_serial
    ):
        raise ValueError("Camera rig serial differs between factory calibrations")
    cameras = root.findall("Camera")
    state = root.find("SFConfig/Stateinit")
    if state is None:
        raise ValueError("Missing tracking-body calibration")
    axis_angle = vector(state.attrib["ombc"], 3)
    reference_translation = vector(state.attrib["tbc"], 3)
    angle = math.hypot(*axis_angle)
    scale = math.sin(angle / 2) / angle if angle else 0.5
    reference_rotation = [value * scale for value in axis_angle] + [math.cos(angle / 2)]
    names = ("trackingA", "trackingB", "ctrl-trackingA", "ctrl-trackingB", "rgb-left", "rgb-right")
    if tuple(camera.attrib["cam_name"] for camera in cameras) != names:
        raise ValueError("Unexpected factory camera ordering")
    records = []
    readout_ns = []
    for name, camera in zip(names, cameras, strict=True):
        fields = {element.tag: element.attrib for element in camera}
        optics = fields["Calibration"]
        width, height = map(int, optics["size"].split())
        focal = vector(optics["focal_length"], 2)
        principal = vector(optics["principal_point"], 2)
        radial = vector(optics["radial_distortion"], 6)
        if (
            optics["model"] != "FISHEYE_4_PARAMETERS"
            or any(radial[4:])
            or min(width, height, *focal) <= 0
        ):
            raise ValueError(f"Unsupported factory optics: {name}")
        rig = fields["Rig"]
        rotation = vector(rig["rowMajorRotationMat"], 9)
        translation = vector(rig["translation"], 3)
        (delta,) = vector(fields["TimeAlignment"]["delta"], 1)
        if name in ("rgb-left", "rgb-right"):
            shutter = fields["RollingShutter"]
            (line_seconds,) = vector(shutter["linetime"], 1)
            if (
                shutter["isRollingShutter"] != "true"
                or not 0 < line_seconds * (height - 1) < 1 / 90
            ):
                raise ValueError(f"Invalid rolling shutter for {name}")
            readout_ns.append(round(line_seconds * (height - 1) * 1e9))
        values = [initializer(v) for v in (focal, principal, radial[:4], rotation, translation)]
        records.append(f'    {{"{name}", {width}, {height}, {", ".join(values)}, {delta!r}}},\n')
    (staging / "vrx_qvr_camera_factory_calibration.h").write_text(
        "#pragma once\n#include \"vrx_qvr_camera.h\"\nnamespace vrx {\n"
        f'inline constexpr char factory_camera_rig_serial[] = "{rig_serial}";\n'
        f"inline constexpr int64_t factory_camera_mtime = {camera_mtime};\n"
        "inline constexpr char factory_camera_timestamp[] = "
        f'"{datetime.fromtimestamp(camera_mtime, timezone.utc):%Y-%m-%dT%H:%M:%SZ}";\n'
        "inline constexpr std::array<double, 4> factory_body_from_tracking_a_xyzw"
        f"{initializer(reference_rotation)};\n"
        "inline constexpr std::array<double, 3> factory_tracking_a_origin_in_body_m"
        f"{initializer(reference_translation)};\n"
        "inline constexpr std::array<uint64_t, 2> factory_rgb_readout_ns"
        f"{initializer(readout_ns)};\n"
        "inline constexpr QvrCameraCalibration factory_camera_calibration[]{\n"
        + "".join(records)
        + "};\n}  // namespace vrx\n",
        encoding="ascii",
    )


def inspect_elf(readelf: Path, executable: Path) -> dict[str, object]:
    text = subprocess.run(
        [str(readelf), "-h", "-l", "-d", str(executable)],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout
    needed = re.findall(r"Shared library: \[([^]]+)\]", text)
    stack = next((line for line in text.splitlines() if "GNU_STACK" in line), "")
    flags = next((token for token in stack.split() if token in ("RW", "RWE")), "")
    if "AArch64" not in text or "ELF64" not in text or needed != NEEDED or flags != "RW":
        raise ValueError(f"Unexpected ELF architecture/dependencies/stack: {needed}, {flags}")
    return {"class": "ELF64", "machine": "AArch64", "needed": needed, "gnu_stack": flags}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vrx-persist", required=True, type=Path)
    parser.add_argument("--ext4-module", required=True, type=Path)
    parser.add_argument("--sdk-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    persist = args.vrx_persist.resolve()
    ext4_module = args.ext4_module.resolve()
    sdk = args.sdk_root.resolve()
    output = args.output.resolve()
    require(output.is_relative_to(PROJECT / "out"), "Output must stay under project out/")
    require(not output.exists(), f"Output directory already exists: {output}")
    require(persist.is_file() and persist.stat().st_size == PERSIST_BYTES, "Persist size mismatch")
    require(file_sha(persist) == PERSIST_SHA, "Persist SHA mismatch")
    verify_source_tree()
    ndk = sdk / "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin"
    for name, expected in TOOLS.items():
        path = ndk / name
        require(path.is_file(), f"Missing SDK tool: {path}")
        require(file_sha(path) == expected, f"SDK tool hash mismatch: {name}")
    output.mkdir(parents=True, exist_ok=False)
    staging = output / "staging"
    staging.mkdir()
    stage_calibrations(persist, staging, ext4_module)
    binary = output / "vrx-qvr-pose-probe"
    env = {**os.environ, "TEMP": str(staging), "TMP": str(staging)}
    cmd = [
        str(ndk / "clang++.exe"),
        "--target=aarch64-linux-android32", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror",
        f"-fmacro-prefix-map={sdk.as_posix()}={SDK_DIAGNOSTIC_PREFIX}",
        "-static-libstdc++",
        str(HERE / "vrx_qvr_pose_probe.cpp"), str(HERE / "vrx_qvr_head.cpp"),
        "-DVRX_QVR_BROKER_EXERCISE", "-I", str(HERE / "include"),
        str(HERE / "vrx_headtracker_broker.cpp"), str(HERE / "vrx_space_bridge.cpp"), "-lbinder_ndk",
        "-DVRX_QVR_META_PUBLISH", "-I", str(staging),
        "-DVRX_START_TRACKING_ON_MOUNT", "-DVRX_SUPERVISE_HEAD_PUBLISHER",
        "-DVRX_QVR_CAMERA_VERIFY", str(HERE / "vrx_qvr_camera.cpp"),
        "-I", str(staging), "-I", str(HERE), "-Wl,--export-dynamic-symbol=recvmsg",
        "-ldl", "-llog", "-o", str(binary),
    ]
    completed = subprocess.run(cmd, cwd=staging, env=env, capture_output=True, text=True, check=False, timeout=180)
    (output / "compile.log").write_text(completed.stdout + completed.stderr, encoding="utf-8", errors="replace")
    require(completed.returncode == 0, f"QVR pose probe compile failed: {completed.stderr[-1000:]}")
    elf = inspect_elf(ndk / "llvm-readelf.exe", binary)
    actual = file_sha(binary)
    report = {
        "status": "byte_exact" if actual == TARGET_SHA else "built_not_byte_exact",
        "source": "checked-in QVR pose/camera/broker C++ and pinned OpenXR headers",
        "bytes": binary.stat().st_size,
        "sha256": actual,
        "target_bytes": TARGET_BYTES,
        "target_sha256": TARGET_SHA,
        "factory_config_sha256": FACTORY_CONFIG_SHA,
        "factory_camera_sha256": FACTORY_CAMERA_SHA,
        "elf": elf,
        "device_checked": False,
    }
    (output / "verification.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if actual == TARGET_SHA and binary.stat().st_size == TARGET_BYTES else 2


if __name__ == "__main__":
    raise SystemExit(main())
