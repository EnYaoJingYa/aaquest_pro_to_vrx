"""Independently verify the original, arithmetic-only exposure pipeline in synthetic tests."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
ENCODER = HERE.parent / "camera_exposure" / "exposure_exact.h"
sys.path[:0] = [str(HERE.parent / "camera_exposure"), str(HERE.parent / "color_timing")]
from build_camera_exposure import source_check as check_existing_encoder
from build_camera_color_clock import checked_path, environment, headers, regular, require, run, sha_file


def read_lock() -> dict:
    """Validate the test, exact original excerpts, and the existing encoder in place."""
    lock = json.loads(regular(HERE / "source-lock.json").read_text(encoding="utf-8"))
    existing = check_existing_encoder()
    require(existing["wrapper_sha256"] == lock["encoder_header_sha256"],
            "Unexpected existing pure encoder version")
    checked_path(ENCODER, lock["encoder_header_sha256"])
    combined = checked_path(HERE / "composed_exposure.h", lock["header_sha256"]).read_bytes()
    extracts = {
        "decode_source_slice_sha256": br"^int DecodeMetaExposureGain\([\s\S]+?^\}\r?\n\r?\n",
        "source_wire_layout_sha256": br"^struct alignas\(8\) ExposureGainSettings[^\n]+\n",
        "source_limits_type_sha256": br"^struct NativeCameraLimits \{[\s\S]*?^\};\r?\n",
        "source_bounds_lambda_sha256": (
            br"\[pairs\]\(const MetaExposureGainRequest& request,[\s\S]+?^\s{8}\}(?=;)"
        ),
    }
    for field, pattern in extracts.items():
        match = re.search(pattern, combined, re.M)
        require(match is not None and sha256(match.group()).hexdigest() == lock[field],
                "Exact test source range changed: " + field)
    for name, digest in lock["fixtures"].items():
        checked_path(HERE / name, digest)
    return lock


def output_dir(run_id: str) -> Path:
    """Confine all newly created test files to a fresh project output subdirectory."""
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", run_id) is not None, "Invalid run identifier")
    out = PROJECT / "out/system_recovery/camera_exposure_pipeline_test" / run_id
    for path in reversed((out, *out.parents)):
        if path.exists() or path.is_symlink():
            require(path.is_dir() and not path.is_symlink()
                    and not getattr(path.lstat(), "st_file_attributes", 0) & 0x400,
                    "Unsafe output path: " + path.name)
    require(out.resolve().is_relative_to(PROJECT / "out") and not out.exists(), "Output must be fresh")
    return out


def android_verify(out: Path, lock: dict, env: dict) -> dict:
    """Compile Android AArch64 test objects twice without running them on hardware."""
    ndk = PROJECT / "toolchain/local/controller-r27d/toolchains/llvm/prebuilt/windows-x86_64"
    compiler = checked_path(ndk / "bin/clang++.exe", lock["aarch64_clang_sha256"])
    staged = out / "headers"
    staged.mkdir()
    header_count = headers(PROJECT / "toolchain/local/controller-aosp-headers-2df3781.tar.gz", staged)
    flags = [compiler, "--target=aarch64-linux-android32", "-std=c++20", "-O2", "-Wall", "-Wextra",
             "-Werror", "-fPIC", "-nostdinc++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
             "-ffile-prefix-map=" + str(HERE) + "=/vrx-exposure-test",
             "-isystem", staged / "external/libcxx/include", "-I", ENCODER.parent,
             "-c", HERE / "probe_aarch64.cpp"]
    objects = []
    for suffix in ("a", "b"):
        obj = out / ("pipeline-" + suffix + ".o")
        run([*flags, "-o", obj], out, env)
        data = regular(obj).read_bytes()
        require(len(data) >= 20 and data[:6] == b"\x7fELF\x02\x01"
                and struct.unpack_from("<HH", data, 16) == (1, 183), "Unexpected ELF object type")
        objects.append(data)
    require(objects[0] == objects[1], "Independent Android builds differ")
    return {"object_bytes": len(objects[0]), "object_sha256": sha256(objects[0]).hexdigest(),
            "two_builds_identical": True, "extracted_public_headers": header_count,
            "android_runtime_exercised": False}


def windows_verify(sdk: Path, out: Path, lock: dict, env: dict) -> dict:
    """Compile and run only the Windows fixture with synthetic data."""
    sdk = sdk.absolute()
    msvc = sdk / "msvc2022/VC/Tools/MSVC/14.44.35207"
    kit = sdk / "WindowsKits/10"
    clang = checked_path(sdk / "msvc2022/VC/Tools/Llvm/x64/bin/clang++.exe", lock["host_clang_sha256"])
    linker = checked_path(msvc / "bin/Hostx64/x64/link.exe", lock["host_linker_sha256"])
    includes = [msvc / "include",
                *[kit / "Include/10.0.22621.0" / part for part in ("ucrt", "shared", "um")]]
    obj, exe = out / "pipeline-host.obj", out / "pipeline-host.exe"
    run([clang, "--no-default-config", "--target=x86_64-pc-windows-msvc",
         "-fms-compatibility-version=19.44", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-O2",
         "-D_CRT_USE_BUILTIN_OFFSETOF", "-nostdinc++", "-I", ENCODER.parent,
         *[token for path in includes for token in ("-isystem", path)],
         "-c", HERE / "test_pipeline.cpp", "-o", obj], out, env)
    libs = [msvc / "lib/x64", kit / "Lib/10.0.22621.0/ucrt/x64", kit / "Lib/10.0.22621.0/um/x64"]
    run([linker, "/NOLOGO", "/INCREMENTAL:NO", "/BREPRO", f"/OUT:{exe}",
         *[f"/LIBPATH:{path}" for path in libs], obj,
         "libcpmt.lib", "libcmt.lib", "libvcruntime.lib", "libucrt.lib", "kernel32.lib"], out, env)
    result = run([exe], out, env)
    require(result.startswith("PASS wire decode, paired numeric conversion, lane bounds"),
            "Missing synthetic scenario receipt")
    return {"status": "synthetic_pass", "checks": result, "executable_sha256": sha_file(exe)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--sdk-root", type=Path, required=True,
                        help="Pinned Windows SDK tree for the native synthetic fixture")
    args = parser.parse_args()
    try:
        lock, out = read_lock(), output_dir(args.run_id)
        out.mkdir(parents=True, exist_ok=False)
        env = environment(out)
        receipt = {
            "status": "three_stage_pure_exposure_pipeline_test_only_verified",
            "android": android_verify(out, lock, env),
            "windows": windows_verify(args.sdk_root, out, lock, env),
            "current_evidence": lock["current_name_observation"],
            "deployed_function_code_compared": False,
            "complete_backend_compared": False,
            "firmware_image_input": False, "historic_binary_input": False,
            "device_access": False, "camera_data_access": False, "calibration_access": False,
            "ipc_access": False, "release_ready": False,
        }
        with (out / "receipt.json").open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt, indent=2))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Exposure pipeline test refused: {exc}\n")


if __name__ == "__main__":
    main()
