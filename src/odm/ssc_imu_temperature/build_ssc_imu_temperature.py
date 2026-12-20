"""Rebuild the final ODM SSC IMU-temperature executable from source."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
from zipfile import ZipFile


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
BLOBS = PROJECT / "inputs"
EXT4 = PROJECT / "toolchain" / "local" / "python-ext4"
AIDL_ROOT = PROJECT / "src" / "system_recovery" / "imu_library" / "aidl"
PLATFORM_HEADERS = "frameworks/native/libs/binder/ndk/include_platform"
AOSP_HEADER_DIRS = (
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
    PLATFORM_HEADERS,
)
# NDK Binder assertions embed header paths independently of generated AIDL paths.
SDK_DIAGNOSTIC_PREFIX = "E:/Gao_Ji/Ni_Xiang/android-sdk"
HISTORICAL_AIDL_ROOT = (
    r"E:\Gao_Ji\ThinkReality_VRX\analysis_quest\rom_v74_vrx\ssc_imu_zqydre13\temperature_aidl"
)
TARGET_BYTES = 77_208
TARGET_SHA = "0c8fc80dd78afa019e9622c569273136082d726d33a2c31757f38c16aa414592"
API_SHA = "b50401b971b1a8b6dd4cb5eec87937b96dffc3ec"
INPUTS = {
    "vrx_vendor_b.img": (
        BLOBS / "vrx_1154" / "partitions" / "vrx_vendor_b.img",
        874_868_736,
        "684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b",
    ),
    "quest_system.img": (
        BLOBS / "quest_pro_v74" / "partitions" / "quest_system.img",
        1_178_271_744,
        "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf",
    ),
    "gsi_vndk_v30.apex": (
        BLOBS / "dependencies/android_12l_gsi" / "gsi_vndk_v30.apex",
        114_774_647,
        "cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a",
    ),
    "aosp_vndk31_headers_2df3781.tar.gz": (
        BLOBS / "dependencies/toolchains" / "aosp_vndk31_headers_2df3781.tar.gz",
        6_261_357,
        "0e8fd006ebc7ef474954a16554e04070dd8159c5ed50f4a8d3b2f78e8239e8ab",
    ),
}
SOURCES = {
    "vrx_ssc_imu_temperature.cpp": (
        HERE / "vrx_ssc_imu_temperature.cpp",
        18_276,
        "ab99f26a247b39625fc2aa5f2b641aa463a4a067f7ae9600ef7759f7eddeb1a2",
    ),
    "vrx_ssc_temperature_sample.h": (
        HERE / "vrx_ssc_temperature_sample.h",
        1_961,
        "0ed923fc9962d1872d9a480c585bbc45ee9a1e8f0a8b9ca6a5273d518d6d5c31",
    ),
    "vrx_ssc_imu_temperature_binder.cil": (
        HERE / "vrx_ssc_imu_temperature_binder.cil",
        665,
        "8b5f96363846aae318bb9d643dceadb644f347a604b3c575d6955b15075bd40b",
    ),
    "IImuTemperature.aidl": (
        AIDL_ROOT / "vrx/hardware/imutemperature/IImuTemperature.aidl",
        174,
        "b5d9768c7df777e8ab19f8062e2fcf6e2f96ceb7d195bbcc7212199542616a8f",
    ),
    "TemperatureSample.aidl": (
        AIDL_ROOT / "vrx/hardware/imutemperature/TemperatureSample.aidl",
        155,
        "94e5fa2a2bb0a93eed2e1b7e4cf859b9846ada562f0a0184d0d957a85b760265",
    ),
}
SDK_TOOLS = {
    "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin/clang++.exe":
        "b6845879b76d45704bb805178b358f41c1d8562f1f8603256700e752869bceab",
    "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin/ld.lld.exe":
        "f6ac5b7aabb1798955fefe126b1604c949c0d8c135741e3a7cbf06e1b37cfb51",
    "build-tools/35.0.0/aidl.exe":
        "17d33e148d9aec9d1d91c03167c1c2471c9a3991b2f2fc4555b4ff1afc16554a",
}
def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def verify(path: Path, expected_bytes: int | None, expected_sha: str, name: str) -> None:
    require(path.is_file(), f"Missing {name}: {path}")
    if expected_bytes is not None:
        require(path.stat().st_size == expected_bytes, f"Size mismatch: {name}")
    require(sha_file(path) == expected_sha, f"SHA-256 mismatch: {name}")


def read_image_member(image: Path, member: str, expected_sha: str, expected_size: int | None = None) -> bytes:
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(EXT4))
    from ext4 import Volume

    with image.open("rb") as stream:
        data = Volume(stream, offset=0).inode_at(member).open().read()
    if expected_size is not None:
        require(len(data) == expected_size, f"Member size mismatch: {member}")
    require(hashlib.sha256(data).hexdigest() == expected_sha, f"Member hash mismatch: {member}")
    return data


def extract_headers(archive: Path, staging: Path) -> int:
    prefixes = tuple(name + "/" for name in AOSP_HEADER_DIRS)
    count = 0
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if not member.isfile() or not member.name.startswith(prefixes):
                continue
            relative = PurePosixPath(member.name)
            require(
                not relative.is_absolute()
                and ".." not in relative.parts
                and "\\" not in member.name
                and ":" not in member.name,
                f"Invalid archive member: {member.name}",
            )
            destination = staging.joinpath(*relative.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            require(source is not None, f"Missing archive data: {member.name}")
            with source, destination.open("xb") as output:
                shutil.copyfileobj(source, output)
            count += 1
    return count


def generate_aidl(aidl: Path, work: Path) -> tuple[Path, list[str]]:
    generated = work / "gen"
    api = generated / "api"
    headers = generated / "include"
    source = generated / "src"
    files = [
        AIDL_ROOT / "vrx/hardware/imutemperature/IImuTemperature.aidl",
        AIDL_ROOT / "vrx/hardware/imutemperature/TemperatureSample.aidl",
    ]
    common = ["--structured", "-I", str(AIDL_ROOT), *(str(path) for path in files)]
    subprocess.run(
        [str(aidl), "--dumpapi", "--stability=vintf", "--out=" + str(api), *common],
        check=True,
        timeout=120,
    )
    dumped = sorted(api.rglob("*.aidl"))
    require(len(dumped) == 2, "Unexpected AIDL API dump")
    lines = [
        f"{hashlib.sha1(path.read_bytes()).hexdigest()}  ./{path.relative_to(api).as_posix()}\n"
        for path in dumped
    ]
    api_hash = hashlib.sha1(("".join(lines) + "latest\n").encode("ascii")).hexdigest()
    require(api_hash == API_SHA, "Generated AIDL API hash differs")
    subprocess.run(
        [
            str(aidl), "--lang=ndk", "--stability=vintf", "--version=1",
            "--hash=" + api_hash, "--min_sdk_version=30", "--omit_invocation",
            "--out=" + str(source), "--header_out=" + str(headers), *common,
        ],
        check=True,
        timeout=120,
    )
    cpp = sorted(str(path) for path in source.rglob("*.cpp"))
    require(len(cpp) == 2, "Unexpected generated AIDL C++ file count")
    return headers, cpp


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    sdk = args.sdk_root.resolve()
    output = args.output.resolve()
    project_out = PROJECT / "out"
    require(output.is_relative_to(project_out), "Output must stay under project out/")
    require(not output.exists(), f"Output directory already exists: {output}")
    for name, (path, size, expected) in INPUTS.items():
        verify(path, size, expected, name)
    for name, (path, size, expected) in SOURCES.items():
        verify(path, size, expected, name)
    for relative, expected in SDK_TOOLS.items():
        verify(sdk / relative, None, expected, relative)
    output.mkdir(parents=True, exist_ok=False)
    work = output / "work"
    work.mkdir()
    stage = work / "stage"
    stage.mkdir()
    header_count = extract_headers(INPUTS["aosp_vndk31_headers_2df3781.tar.gz"][0], stage)

    libssc = read_image_member(
        INPUTS["vrx_vendor_b.img"][0],
        "/lib64/libssc.so",
        "6dbf45c118948537519a589d457ef75da9d052e54b781679a137420ec7aa7f42",
        120_104,
    )
    libbinder = read_image_member(
        INPUTS["quest_system.img"][0],
        "/system/lib64/libbinder_ndk.so",
        "2b3e5ea752315832575fe50ca4293c22fc866c08b516821888a58351522dc2e7",
        85_696,
    )
    (work / "libssc.so").write_bytes(libssc)
    (work / "libbinder_ndk.so").write_bytes(libbinder)
    sys.path.insert(0, str(EXT4))
    from ext4 import Volume
    with ZipFile(INPUTS["gsi_vndk_v30.apex"][0]) as archive:
        import io

        payload = Volume(io.BufferedReader(io.BytesIO(archive.read("apex_payload.img"))))
        for name, expected_sha in {
            "libc++.so": "c11b1dde676a67cfbc27c8f3c47a5132959e477a12b96f23bb1fb09d66f40dd9",
            "libcutils.so": "0031d87c283735ac3ab2241f5d214d6c460ac9881a02660588b6b912d5537295",
        }.items():
            data = payload.inode_at("/lib64/" + name).open().read()
            require(hashlib.sha256(data).hexdigest() == expected_sha, f"VNDK library mismatch: {name}")
            (work / name).write_bytes(data)

    headers, generated_cpp = generate_aidl(sdk / "build-tools/35.0.0/aidl.exe", work)
    clang = sdk / "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin/clang++.exe"
    binary = output / "vrx-ssc-imu-temperature"
    prefix_map = f"-ffile-prefix-map={work / 'gen'}={HISTORICAL_AIDL_ROOT}"
    env = {**os.environ, "TEMP": str(work), "TMP": str(work)}
    cmd = [
        str(clang),
        "--target=aarch64-linux-android30", "-std=c++20", "-Oz", "-Wall", "-Wextra", "-Werror",
        "-nostdlib++", "-nostdinc++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
        prefix_map,
        f"-fmacro-prefix-map={sdk.as_posix()}={SDK_DIAGNOSTIC_PREFIX}",
        "-isystem", str(stage / "external/libcxx/include"),
        str(HERE / "vrx_ssc_imu_temperature.cpp"),
        "-isystem", str(stage / PLATFORM_HEADERS),
        "-isystem", str(headers),
        *generated_cpp,
        "-L.", "-lssc", "-l:libc++.so", "-lcutils", "-llog", "-l:libbinder_ndk.so",
        "-Wl,--strip-all", "-Wl,--no-undefined", "-o", str(binary),
    ]
    result = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, check=False, timeout=180)
    (output / "compile.log").write_text(result.stdout + result.stderr, encoding="utf-8", errors="replace")
    require(result.returncode == 0, f"SSC IMU temperature compile failed: {result.stderr[-1000:]}")
    actual_sha = sha_file(binary)
    report = {
        "status": "byte_exact" if actual_sha == TARGET_SHA else "built_not_byte_exact",
        "artifact": binary.name,
        "bytes": binary.stat().st_size,
        "sha256": actual_sha,
        "target_bytes": TARGET_BYTES,
        "target_sha256": TARGET_SHA,
        "aidl_api_sha1": API_SHA,
        "public_headers_staged": header_count,
        "historical_path_prefix": HISTORICAL_AIDL_ROOT,
        "device_checked": False,
    }
    (output / "verification.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if actual_sha == TARGET_SHA and binary.stat().st_size == TARGET_BYTES else 2


if __name__ == "__main__":
    raise SystemExit(main())
