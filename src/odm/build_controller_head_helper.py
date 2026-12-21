"""Read-only input extraction and clean offline build of the VRX ODM head helper.

This builds an Android AArch64 ELF only. It does not launch the ELF, touch a
headset, edit or sign an image, change permissions, or run a legacy script.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import math
import sys
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
from zipfile import ZipFile

SOURCE_SHA256 = {
    "vrx_controller_qvr_helper.cpp": "6f9d669c5f0393c104bae779dcec5a953768c8dbba48d8102e89278cd372485a",
    "vrx_controller_qvr_protocol.h": "02cebff7c76491a865695437300522e23f787d4468c33a2ceda713eccbdff1d4",
    "vrx_controller_head_alignment.h": "781214558a2e06d713d0a394f070893b45471d3aa7033417a312c461f91eae13",
    "vrx_qvr_head.cpp": "9895c3be4bbd4d536d0aa46b2cfe12da636fbd9ce8f77be0b34089aa1079f904",
    "vrx_qvr_head.h": "34e7dc195c466b658d9ec35f1b0601f602420374198785fbb010839acc90f424",
}
HEADERS_SHA256 = "0e8fd006ebc7ef474954a16554e04070dd8159c5ed50f4a8d3b2f78e8239e8ab"
GSI_SHA256 = "cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a"
GSI_PAYLOAD_SHA256 = "323e1f5882442067a6e55f061926a85c4a7d122291391ee9141dd121bfa3804b"
DEBUGFS_SHA256 = "cb2228400b88b60e685d7ca8815b7f3d7773aeb53f2943586545b66568dd745a"
LLVM_SHA256 = {
    "clang++.exe": "b6845879b76d45704bb805178b358f41c1d8562f1f8603256700e752869bceab",
    "llvm-readelf.exe": "cf388203d30c2b5aa5cb3b274d128ed76c54aeb6f075ab3c3431897abcaf8da3",
    "ld.lld.exe": "f6ac5b7aabb1798955fefe126b1604c949c0d8c135741e3a7cbf06e1b37cfb51",
}
GSI_LIBS = {
    "libhidlbase.so": "7bfbd57ee8afbde1c1be2ff7a710a56afad1e7f4e6501660d8074c8e8493aba5",
    "libbase.so": "70f3f1b58a36aba2420882c8b86a58be4b90c50f2e0829ca7c44a998967d76bf",
    "libcutils.so": "0031d87c283735ac3ab2241f5d214d6c460ac9881a02660588b6b912d5537295",
    "libutils.so": "8a214952c74211d24913257f9f30dac04609d0a42c047c0f2970975a7d54df56",
    "libc++.so": "c11b1dde676a67cfbc27c8f3c47a5132959e477a12b96f23bb1fb09d66f40dd9",
}
QUEST_LIBS = {
    "libhidltransport.so": "77b2237332185382961593a302cb9fe7fc396ab27e7c79de894388a6f17f1862",
    "liblog.so": "9c79abbe94c7ed4813d9b159cf33bd0a542285fdbd8c6af2baf21d74f83202f3",
}
INCLUDE_DIRS = (
    "external/libcxx/include",
    "out/soong/.intermediates/system/libhidl/transport/base/1.0/android.hidl.base@1.0_genc++_headers/gen",
    "out/soong/.intermediates/system/libhidl/transport/manager/1.0/android.hidl.manager@1.0_genc++_headers/gen",
    "system/core/libcutils/include",
    "system/core/libutils/include",
    "system/libbase/include",
    "system/libfmq/base",
    "system/libhidl/base/include",
    "system/libhidl/transport/include",
    "system/libhwbinder/include",
    "system/logging/liblog/include_vndk",
    "system/libfmq/include",
    "system/core/libsystem/include",
    "hardware/libhardware/include",
)
REFERENCE_SHA256 = "576efbfce3de24cf8f765c3b34d232073cb25323a2423f6070a3966754b0a745"
NEEDED = [
    "libhidltransport.so",
    "libhidlbase.so",
    "libbase.so",
    "libcutils.so",
    "libutils.so",
    "libc++.so",
    "liblog.so",
    "libdl.so",
    "libm.so",
    "libc.so",
]


def check_file(path: Path, expected: str) -> None:
    """Verify an exact input without mapping a complete image into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch: {path.name}")


def extract_headers(path: Path, staging: Path) -> None:
    """Extract only known header subtrees and never write links."""
    prefixes = tuple(f"{item}/" for item in INCLUDE_DIRS)
    with tarfile.open(path, mode="r:gz") as archive:
        for member in archive:
            if not member.isfile() or not member.name.startswith(prefixes):
                continue
            name = PurePosixPath(member.name)
            if (
                name.is_absolute()
                or ".." in name.parts
                or "\\" in member.name
                or ":" in member.name
            ):
                raise ValueError(f"Invalid header archive member: {member.name}")
            target = staging.joinpath(*name.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            contents = archive.extractfile(member)
            if contents is None:
                raise ValueError(f"Unreadable header archive member: {member.name}")
            with contents, target.open("xb") as output:
                shutil.copyfileobj(contents, output)


def extract_libs(
    debugfs: Path, image: Path, target: Path, prefix: str, files: dict[str, str]
) -> None:
    """Read specific library paths using debugfs without its write flag."""
    for name, expected in files.items():
        proc = subprocess.run(
            [str(debugfs), "-R", f"cat {prefix}{name}", str(image)],
            capture_output=True,
            check=True,
            timeout=90,
        )
        if not proc.stdout.startswith(b"\x7fELF"):
            raise ValueError(f"Missing or invalid ELF input: {name}")
        if hashlib.sha256(proc.stdout).hexdigest() != expected:
            raise ValueError(f"Read-only extraction hash mismatch: {name}")
        (target / name).write_bytes(proc.stdout)


def inspect_elf(readelf: Path, executable: Path) -> dict[str, object]:
    """Check architecture and loader properties without executing the output."""
    result = subprocess.run(
        [str(readelf), "-h", "-l", "-d", str(executable)],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout
    needed = re.findall(r"Shared library: \[([^]]+)\]", result)
    stack = next((line for line in result.splitlines() if "GNU_STACK" in line), "")
    flags = next((token for token in stack.split() if token in ("RW", "RWE")), "")
    if "AArch64" not in result or "ELF64" not in result or needed != NEEDED or flags != "RW":
        raise ValueError(f"Unexpected ELF architecture/dependencies/stack: {needed}, {flags}")
    return {"class": "ELF64", "machine": "AArch64", "needed": needed, "gnu_stack": flags}


def factory_header(persist: Path) -> tuple[str, str]:
    """Read the same pinned calibration as the VRX camera and QVR builds."""
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / "src/odm/qvr_pose_probe"), str(root / "toolchain/local/python-ext4")]
    import build_qvr_pose_probe as probe
    from ext4 import Volume

    check_file(persist, probe.PERSIST_SHA)
    with persist.open("rb") as stream:
        raw, _ = probe.read_persist_member(Volume(stream), "/slam/xr_device_config.json",
                                            probe.FACTORY_CONFIG_SHA)
    config = json.loads(raw)
    sensor = config["sensor"]
    if config["version"] != "0.1.7" or sensor.get("imu2DisplayTransform") is not None:
        raise ValueError("Unexpected VRX head coordinate convention")

    def vector(xyz) -> str:
        if len(xyz) != 3 or not all(math.isfinite(v) for v in xyz):
            raise ValueError("Invalid head calibration vector")
        return "{" + ", ".join(f"{float(v)!r}f" for v in xyz) + "}"

    angles, offset = sensor["sensorOrientationCorrect"], sensor["sensorHeadOffset"]
    # S1154 libsctrl Context::load_device_config (0x133188..0x133368)
    # leaves R(rotvec) * (0,0,offset.z) in the publish transform. The X/Y
    # terms cancel. Monado's independent head transform uses Euler angles.
    x, y, z = map(math.radians, angles)
    theta = math.hypot(x, y, z)
    a = math.sin(theta) / theta if theta else 1.0
    b = 2 * (math.sin(theta / 2) / theta)**2 if theta else 0.5
    axis = (x*z*b + y*a, y*z*b - x*a, 1 - (x*x + y*y)*b)
    publish = tuple(t * offset[2] for t in axis)
    quality = float(sensor["minPoseQuality"])
    if not 0 < quality <= 1:
        raise ValueError("Invalid minimum tracking quality")
    code = ("constexpr vrx::HeadCalibration3D kFactoryHeadCalibration{"
            + vector(angles) + ", " + vector(offset)
            + f", {quality!r}f, " + vector(publish) + "};\n")
    return code, probe.FACTORY_CONFIG_SHA


def run(args: argparse.Namespace) -> int:
    source = Path(__file__).resolve().parent
    project = source.parents[1]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", args.run_name):
        raise ValueError("run-name must contain lowercase alphanumeric characters or hyphens")
    output = project / "out" / "odm" / args.run_name
    if not output.resolve().is_relative_to(project):
        raise ValueError("Build output resolves outside project")
    compiler = args.llvm_bin / "clang++.exe"
    for name, expected in LLVM_SHA256.items():
        check_file(args.llvm_bin / name, expected)
    for name, expected in SOURCE_SHA256.items():
        check_file(source / name, expected)
    check_file(args.headers, HEADERS_SHA256)
    check_file(args.vndk, GSI_SHA256)
    check_file(args.debugfs, DEBUGFS_SHA256)
    output.mkdir(parents=True, exist_ok=False)
    staging = output / "staging"
    staging.mkdir()
    calibration, config_sha = factory_header(args.vrx_persist)
    extract_headers(args.headers, staging)
    payload = staging / "gsi-vndk30-payload.img"
    with ZipFile(args.vndk) as gsi:
        with gsi.open("apex_payload.img") as original, payload.open("xb") as unzipped:
            shutil.copyfileobj(original, unzipped)
    check_file(payload, GSI_PAYLOAD_SHA256)
    extract_libs(args.debugfs, payload, staging, "/lib64/", GSI_LIBS)
    extract_libs(args.debugfs, args.quest_system, staging, "/system/lib64/", QUEST_LIBS)
    destination = output / "vrx-controller-head-helper"
    include_flags = [
        argument for folder in INCLUDE_DIRS for argument in ("-isystem", str(staging / folder))
    ]
    env = os.environ.copy()
    env.update(TEMP=str(staging), TMP=str(staging))
    cmd = [
        str(compiler),
        "--target=aarch64-linux-android32",
        "-std=c++20",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-fno-rtti",
        "-nostdinc++",
        "-nostdlib++",
        "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
        f"-fmacro-prefix-map={staging}=/vrx-v365/build",
        "-I", str(staging), *include_flags,
        "-L.",
        str(source / "vrx_controller_qvr_helper.cpp"),
        str(source / "vrx_qvr_head.cpp"),
        "-lhidltransport",
        "-lhidlbase",
        "-lbase",
        "-lcutils",
        "-lutils",
        "-l:libc++.so",
        "-llog",
        "-ldl",
        "-Wl,--strip-all",
        "-Wl,--no-undefined",
        "-o",
        str(destination),
    ]
    generated = staging / "vrx_factory_head.inc"
    try:
        generated.write_text(calibration, encoding="ascii")
        subprocess.run(cmd, cwd=staging, env=env, check=True, timeout=120)
    finally:
        generated.unlink(missing_ok=True)
    elf = inspect_elf(args.llvm_bin / "llvm-readelf.exe", destination)
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    report = {
        "status": "factory_head_built",
        "factory_config_sha256": config_sha,
        "source": "checked-in C++ and headers",
        "build": "Android NDK r27d, Android API 32",
        "bytes": destination.stat().st_size,
        "sha256": digest,
        "v365_odm_helper_sha256": REFERENCE_SHA256,
        "elf": elf,
        "device_checked": False,
    }
    (output / "verification.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("llvm-bin", "headers", "vndk", "quest-system", "debugfs"):
        parser.add_argument(f"--{name}", type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--vrx-persist", type=Path, default=Path(__file__).resolve().parents[2] / "inputs/device/vrx_1154/vrx_persist.img")
    parser.add_argument("--run-name", required=True)
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
