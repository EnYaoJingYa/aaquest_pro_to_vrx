"""Build the source-locked VRX IMU service dependency without a device."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import re
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
SONAME = "libvrx_meta_imu.so"
# Binder assertions in the generated AIDL translation units use NDK __FILE__.
SDK_DIAGNOSTIC_PREFIX = "E:/Gao_Ji/Ni_Xiang/android-sdk"
TARGET_SIZE = 226560
TARGET_SHA = "5180d863e5063a88a7d93bc301ef02a4534c3b9663358431295bc801abda13ff"
API_SHA = "b50401b971b1a8b6dd4cb5eec87937b96dffc3ec"

TRANSLATION_UNITS = (
    "vrx_meta_imu.cpp",
    "vrx_meta_imu_codec.cpp",
    "vrx_meta_ssc_temperature.cpp",
    "vrx_android_direct_imu.cpp",
    "vrx_meta_fmq_signal.cpp",
    "vrx_meta_imu_packet.cpp",
    "vrx_meta_camera_calibration.cpp",
)
LOCAL_HEADERS = (
    "vrx_meta_imu.h",
    "vrx_android_imu.h",
    "vrx_sensor_time.h",
    "vrx_meta_fmq_signal.h",
    "vrx_meta_imu_packet.h",
    "vrx_imu_startup_rate.h",
    "vrx_ssc_temperature_sample.h",
    "vrx_meta_camera_calibration.h",
    "vrx_qvr_camera.h",
)
AIDL_FILES = ("IImuTemperature.aidl", "TemperatureSample.aidl")
PACKAGE_PATH = Path("vrx/hardware/imutemperature")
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
)
BLOBS = PROJECT / "inputs"
AOSP_ARCHIVE = BLOBS / "dependencies/toolchains" / "aosp_vndk31_headers_2df3781.tar.gz"
AOSP_SHA = "0e8fd006ebc7ef474954a16554e04070dd8159c5ed50f4a8d3b2f78e8239e8ab"
VNDK_APEX = BLOBS / "dependencies/android_12l_gsi" / "gsi_vndk_v30.apex"
VNDK_SHA = "cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a"
NDK_BIN = Path("ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin")
AIDL_TOOL = Path("build-tools/35.0.0/aidl.exe")
TOOL_PINS = {
    NDK_BIN / "clang++.exe": "b6845879b76d45704bb805178b358f41c1d8562f1f8603256700e752869bceab",
    NDK_BIN / "ld.lld.exe": "f6ac5b7aabb1798955fefe126b1604c949c0d8c135741e3a7cbf06e1b37cfb51",
    AIDL_TOOL: "17d33e148d9aec9d1d91c03167c1c2471c9a3991b2f2fc4555b4ff1afc16554a",
}
DONOR_ROOT = BLOBS / "quest_pro_v74" / "partitions"
DONORS = {
    "quest_system.img": (
        1178271744,
        "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf",
        {
            "/system/lib64/libfmq.so": (15160, "bcc5b746a3dab7c7acb049143e2f5d20a8fb4e326d0a4da2d75e259429a9570c"),
            "/system/lib64/libbinder_ndk.so": (85696, "2b3e5ea752315832575fe50ca4293c22fc866c08b516821888a58351522dc2e7"),
            "/system/lib64/liblog.so": (62272, "9c79abbe94c7ed4813d9b159cf33bd0a542285fdbd8c6af2baf21d74f83202f3"),
        },
    ),
    "quest_system_ext.img": (
        1357778944,
        "ff249729db14b2014688ee3431df3289028ffaef16ed1a74d557926cb80eea4b",
        {
            "/lib64/vendor.oculus.hardware.sensors@1.0.so": (
                1518424, "d1d978c27983cf98240554e27acb94a81cf833f434e7be73c8ea70054f0a9265",
            ),
        },
    ),
}
VNDK_MEMBERS = {
    "libhidlbase.so": (694976, "7bfbd57ee8afbde1c1be2ff7a710a56afad1e7f4e6501660d8074c8e8493aba5"),
    "libutils.so": (122920, "8a214952c74211d24913257f9f30dac04609d0a42c047c0f2970975a7d54df56"),
    "libc++.so": (710816, "c11b1dde676a67cfbc27c8f3c47a5132959e477a12b96f23bb1fb09d66f40dd9"),
    "libcutils.so": (70344, "0031d87c283735ac3ab2241f5d214d6c460ac9881a02660588b6b912d5537295"),
}
ELF_READER = HERE.parent / "build_stock_ui_subset.py"
READER_SHA = "7d8b4850190f9d7200832105e06dc911ecf746da8d503610ef0a92fb627854cf"


class BuildError(Exception):
    """The component build could not proceed or satisfy its pins."""


def require(condition: bool, message: str) -> None:
    """Reject unexpected inputs or results without attempting a fallback."""
    if not condition:
        raise BuildError(message)


def regular_file(path: Path) -> os.stat_result:
    """Accept a regular, non-reparse input file only."""
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 1024),
        f"Not a plain file: {path.name}",
    )
    return info


def safe_directory(path: Path) -> None:
    """Require that a stage stays in a real directory and cannot follow a junction."""
    info = path.lstat()
    require(
        stat.S_ISDIR(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 1024),
        f"Not a plain directory: {path.name}",
    )


def stream_sha(stream: BinaryIO) -> str:
    """Hash a file stream without buffering the full image in memory."""
    digest = hashlib.sha256()
    while block := stream.read(1 << 20):
        digest.update(block)
    return digest.hexdigest()


def verify_file(path: Path, expected_sha: str) -> None:
    """Check an on-disk input before using it."""
    regular_file(path)
    with path.open("rb") as stream:
        require(stream_sha(stream) == expected_sha, f"SHA-256 differs: {path.name}")


def read_pinned_inputs() -> tuple[dict[str, bytes], dict[str, bytes]]:
    """Read only the declared source files and AIDL; verify their exact bytes."""
    lock_file = HERE / "source-lock.json"
    regular_file(lock_file)
    lock = json.loads(lock_file.read_text(encoding="utf-8"))
    require(lock.get("schema") == "vrx_imu_v336_source_lock_v1", "Unexpected source-lock schema")
    require(lock.get("translation_units") == list(TRANSLATION_UNITS), "Translation-unit list differs")
    require(set(lock["native"]) == set(TRANSLATION_UNITS + LOCAL_HEADERS), "Unexpected native source set")
    require(set(lock["aidl"]) == set(AIDL_FILES), "Unexpected AIDL source set")
    native: dict[str, bytes] = {}
    interfaces: dict[str, bytes] = {}
    for entries, parent, output in (
        (lock["native"], HERE / "source", native),
        (lock["aidl"], HERE / "aidl" / PACKAGE_PATH, interfaces),
    ):
        for name, expected in entries.items():
            path = parent / name
            require(regular_file(path).st_size == expected["bytes"], f"Source size differs: {name}")
            data = path.read_bytes()
            require(hashlib.sha256(data).hexdigest() == expected["sha256"], f"Source SHA differs: {name}")
            output[name] = data
    return native, interfaces


def read_stock_libraries() -> tuple[dict[str, bytes], dict[str, dict[str, str | int]]]:
    """Read only the eight named original linker inputs; never open a readback."""
    regular_file(ELF_READER)
    source = ELF_READER.read_bytes().replace(b"\r\n", b"\n")
    require(hashlib.sha256(source).hexdigest() == READER_SHA, "Pinned stock-image reader changed")
    spec = importlib.util.spec_from_file_location("imu_v336_stock_reader", ELF_READER)
    require(spec is not None and spec.loader is not None, "Cannot load reviewed stock-image reader")
    module = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    exec(compile(source, str(ELF_READER), "exec"), module.__dict__)
    ext4 = module.load_ext4()
    files: dict[str, bytes] = {}
    ledger: dict[str, dict[str, str | int]] = {}

    def read_member(volume, path: str, size: int, digest: str, donor_name: str) -> None:
        name = path.rsplit("/", 1)[-1]
        inode = volume.inode_at(path)
        mode = int(getattr(inode.i_mode, "value", inode.i_mode))
        require(stat.S_ISREG(mode) and int(inode.i_size) == size, f"Unexpected stock member: {name}")
        with inode.open() as content:
            data = content.read()
        require(len(data) == size and hashlib.sha256(data).hexdigest() == digest, f"Stock member differs: {name}")
        files[name] = data
        ledger[name] = {"bytes": size, "sha256": digest, "source": donor_name}

    for name, (image_size, image_sha, members) in DONORS.items():
        path = DONOR_ROOT / name
        require(regular_file(path).st_size == image_size, f"Stock image size differs: {name}")
        with path.open("rb") as stream:
            require(stream_sha(stream) == image_sha, f"Stock image SHA differs: {name}")
            stream.seek(0)
            volume = ext4.Volume(stream)
            for member, (size, digest) in members.items():
                read_member(volume, member, size, digest, name)
    with zipfile.ZipFile(VNDK_APEX) as archive:
        payloads = [item for item in archive.infolist() if item.filename == "apex_payload.img"]
        require(len(payloads) == 1 and 0 < payloads[0].file_size < 384 * 1024 * 1024, "Unexpected GSI APEX payload")
        with io.BufferedReader(io.BytesIO(archive.read(payloads[0]))) as stream:
            volume = ext4.Volume(stream)
            for member, (size, digest) in VNDK_MEMBERS.items():
                read_member(volume, "/lib64/" + member, size, digest, VNDK_APEX.name)
    return files, ledger


def stage_headers(stage: Path) -> int:
    """Extract only regular, selected public header members into a fresh stage."""
    prefixes = tuple(name + "/" for name in (*AOSP_HEADER_DIRS, PLATFORM_HEADERS))
    seen: set[str] = set()
    with tarfile.open(AOSP_ARCHIVE, "r:gz") as archive:
        for member in archive:
            if not member.isfile() or not member.name.startswith(prefixes):
                continue
            relative = PurePosixPath(member.name)
            require(
                not relative.is_absolute() and "\\" not in member.name and ":" not in member.name
                and ".." not in relative.parts,
                "Unexpected AOSP member path",
            )
            identity = member.name.casefold()
            require(identity not in seen and member.size < 16 * 1024 * 1024, "Unexpected AOSP member")
            seen.add(identity)
            destination = stage.joinpath(*relative.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            stream = archive.extractfile(member)
            require(stream is not None, "Missing AOSP header data")
            with stream, destination.open("xb") as output:
                output.write(stream.read())
    require(all((stage / name).is_dir() for name in (*AOSP_HEADER_DIRS, PLATFORM_HEADERS)), "Incomplete AOSP headers")
    return len(seen)


def run_tool(args: list[str | Path], cwd: Path, temp_dir: Path, phase: str) -> None:
    """Invoke one approved SDK tool; surface a real error and do not take another path."""
    result = subprocess.run(
        [str(arg) for arg in args],
        cwd=cwd,
        env={**os.environ, "TMP": str(temp_dir), "TEMP": str(temp_dir)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        timeout=180,
        check=False,
    )
    if result.returncode:
        first_error = next(
            (line.strip() for line in result.stdout.splitlines() if re.search(r"\b(?:error:|undefined symbol:)", line)),
            "",
        )
        raise BuildError(f"{phase} exited {result.returncode}" + (f": {first_error[:320]}" if first_error else ""))


def generate_aidl(sdk: Path, stage: Path, package: Path, temp_dir: Path) -> tuple[Path, list[Path]]:
    """Regenerate the V1 NDK bindings and check the exact historical API digest."""
    root = stage / "temperature_aidl"
    api = root / "api"
    header_dir = root / "include"
    implementation = root / "src"
    source_root = package.parents[2]
    arguments = ["--structured", "-I", str(source_root), *(str(package / name) for name in AIDL_FILES)]
    aidl = sdk / AIDL_TOOL
    run_tool(
        [aidl, "--dumpapi", "--stability=vintf", "--out=" + str(api), *arguments],
        stage, temp_dir, "AIDL API dump",
    )
    dumped = sorted(api.rglob("*.aidl"))
    require(len(dumped) == len(AIDL_FILES), "Unexpected AIDL API file count")
    fingerprints = [
        f"{hashlib.sha1(path.read_bytes()).hexdigest()}  ./{path.relative_to(api).as_posix()}\n" for path in dumped
    ]
    api_sha = hashlib.sha1(("".join(fingerprints) + "latest\n").encode("ascii")).hexdigest()
    require(api_sha == API_SHA, "Generated V1 AIDL API differs")
    run_tool(
        [
            aidl, "--lang=ndk", "--stability=vintf", "--version=1", "--hash=" + api_sha,
            "--min_sdk_version=30", "--omit_invocation", "--out=" + str(implementation),
            "--header_out=" + str(header_dir), *arguments,
        ],
        stage, temp_dir, "AIDL NDK code generation",
    )
    generated = sorted(implementation.rglob("*.cpp"))
    require([file.name for file in generated] == ["IImuTemperature.cpp", "TemperatureSample.cpp"], "Unexpected AIDL C++")
    return header_dir, generated


def shared_command(
    sdk: Path, stage: Path, native_dir: Path, generated_headers: Path, generated: list[Path], binary: Path,
) -> list[str | Path]:
    """Declare the original ordered SO arguments, distinct from the separate service executable."""
    prefix_map = [
        f"-ffile-prefix-map={form}={target}"
        for path, target in ((stage, "/vrx-build"), (native_dir, "/vrx-rom"))
        for form in (str(path), path.as_posix())
    ]
    includes = [arg for path in AOSP_HEADER_DIRS for arg in ("-isystem", str(stage / path))]
    return [
        sdk / NDK_BIN / "clang++.exe",
        "--target=aarch64-linux-android32", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror",
        "-fno-rtti", "-nostdinc++", "-nostdlib++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
        f"-fmacro-prefix-map={sdk.as_posix()}={SDK_DIAGNOSTIC_PREFIX}",
        *prefix_map, *includes, "-L.", "-isystem", str(stage / PLATFORM_HEADERS),
        "-isystem", str(generated_headers), *generated, *(native_dir / name for name in TRANSLATION_UNITS),
        "-l:vendor.oculus.hardware.sensors@1.0.so", "-lhidlbase", "-lutils", "-lcutils", "-l:libc++.so",
        "-llog", "-landroid", "-lfmq", "-l:libbinder_ndk.so", "-shared", "-fPIC", "-Wl,--no-undefined",
        "-Wl,-soname,libvrx_meta_imu.so", "-o", binary,
    ]


def run_path(run_id: str) -> Path:
    """Select a single newly named output under the component's owned directory."""
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", run_id) is not None, "Invalid --run-id")
    return PROJECT / "out" / "system_recovery" / "imu" / run_id


def prepare_output(destination: Path) -> None:
    """Reject output redirects and any reused run-id before making the directory."""
    safe_directory(PROJECT)
    parent = PROJECT
    for part in destination.relative_to(PROJECT).parts[:-1]:
        parent = parent / part
        parent.mkdir(exist_ok=True)
        safe_directory(parent)
    require(parent.resolve(strict=True) == destination.parent, "Output directory redirected")
    destination.mkdir(exist_ok=False)
    safe_directory(destination)


def verify_elf(path: Path) -> tuple[int, str, bool]:
    """Check AArch64 ET_DYN and compare whole-file length and digest to the locked B component."""
    size = regular_file(path).st_size
    with path.open("rb") as stream:
        header = stream.read(20)
        require(
            len(header) == 20 and header[:6] == b"\x7fELF\x02\x01" and struct.unpack_from("<HH", header, 16) == (3, 183),
            "Unexpected shared-object target",
        )
        stream.seek(0)
        checksum = stream_sha(stream)
    return size, checksum, (size, checksum) == (TARGET_SIZE, TARGET_SHA)


def build(sdk: Path, destination: Path) -> dict:
    """Build the component from this project only, except for the explicitly located pinned SDK."""
    require(os.name == "nt", "This component is pinned to the native Windows Android SDK")
    require(not destination.exists() and not destination.is_symlink(), "Run output already exists")
    native, interfaces = read_pinned_inputs()
    for path, digest in TOOL_PINS.items():
        verify_file(sdk / path, digest)
    verify_file(AOSP_ARCHIVE, AOSP_SHA)
    verify_file(VNDK_APEX, VNDK_SHA)
    libraries, library_receipt = read_stock_libraries()
    prepare_output(destination)
    binary = destination / SONAME
    with tempfile.TemporaryDirectory(prefix="stage-", dir=destination) as temporary:
        work = Path(temporary)
        safe_directory(work)
        require(work.resolve(strict=True).parent == destination, "Temporary directory redirected")
        stage, native_dir, scratch_temp = (work / name for name in ("staging", "src", "tmp"))
        for folder in (stage, native_dir, scratch_temp):
            folder.mkdir()
        package = work / "aidl" / PACKAGE_PATH
        package.mkdir(parents=True)
        for files, folder in ((native, native_dir), (interfaces, package), (libraries, stage)):
            for name, data in files.items():
                (folder / name).write_bytes(data)
        header_count = stage_headers(stage)
        generated_headers, generated = generate_aidl(sdk, stage, package, scratch_temp)
        run_tool(
            shared_command(sdk, stage, native_dir, generated_headers, generated, binary),
            stage, scratch_temp, "Native AArch64 IMU shared link",
        )
        size, digest, exact = verify_elf(binary)
    result = {
        "schema": "vrx_imu_v336_build_result_v1",
        "status": "source_build_passed",
        "source_lock_sha256": hashlib.sha256((HERE / "source-lock.json").read_bytes()).hexdigest(),
        "recipe_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "component": "imu-v336",
        "artifact": binary.relative_to(PROJECT).as_posix(),
        "bytes": size,
        "sha256": digest,
        "expected_bytes": TARGET_SIZE,
        "expected_sha256": TARGET_SHA,
        "reference_basis": "pinned manual SYSTEM_EXT_B file identity; reference not read at build time",
        "exact_b": exact,
        "native_translation_units": list(TRANSLATION_UNITS),
        "source_files_verified": len(native),
        "aidl_api_sha1": API_SHA,
        "public_headers_staged": header_count,
        "link_inputs": library_receipt,
        "readback_used_as_build_input": False,
        "historical_binary_used_as_build_input": False,
        "private_calibration_used": False,
        "device_access": False,
        "service_exe_built": False,
        "deployable": False,
    }
    with (destination / "result.json").open("x", encoding="utf-8", newline="\n") as receipt:
        receipt.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return result


def main(argv: list[str] | None = None) -> int:
    """Run only the explicit SO component and return nonzero for invalid source, toolchain or ELF."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", type=Path, default=BLOBS / "dependencies/toolchains" / "android-sdk")
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)
    try:
        result = build(args.sdk_root.resolve(), run_path(args.run_id))
    except (BuildError, OSError, subprocess.TimeoutExpired, zipfile.BadZipFile, tarfile.TarError) as error:
        print(json.dumps({"status": "build_failed", "component": "imu-v336", "error": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
