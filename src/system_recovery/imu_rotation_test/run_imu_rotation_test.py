"""Rebuild and verify the exact V336 IMU rotation math in isolated synthetic tests."""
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
sys.path.insert(0, str(HERE.parent / "color_timing"))
from build_camera_color_clock import checked_path, environment, headers, regular, require, run, sha_file


def source_gate() -> dict:
    """Verify exact original source excerpts and both isolated fixtures."""
    lock = json.loads(regular(HERE / "source-lock.json").read_text(encoding="utf-8"))
    header = checked_path(HERE / "imu_rotation_exact.h", lock["pinned_header_sha256"]).read_bytes()
    guards = {
        "proper_rotation": br"^bool ProperRotation\([\s\S]+?^\}\r?\n\r?\n",
        "rotate": br"^std::array<float, 3> Rotate\([\s\S]+?^\}\r?\n\r?\n",
    }
    for name, expr in guards.items():
        match = re.search(expr, header, re.M)
        require(match is not None and sha256(match.group()).hexdigest() == lock["source_slices"][name]["sha256"],
                "Historical source range digest mismatch: " + name)
    for name, digest in lock["fixtures"].items():
        checked_path(HERE / name, digest)
    return lock


def fresh_out(run_id: str) -> Path:
    """Only write to a new scratch subdirectory under project out."""
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", run_id) is not None, "Invalid run identifier")
    out = PROJECT / "out/system_recovery/imu_rotation_test" / run_id
    for path in reversed((out, *out.parents)):
        if path.exists() or path.is_symlink():
            require(path.is_dir() and not path.is_symlink()
                    and not getattr(path.lstat(), "st_file_attributes", 0) & 0x400,
                    "Output path is a reparse point or is not a directory")
    require(out.resolve().is_relative_to(PROJECT / "out") and not out.exists(), "Output is not fresh")
    return out


def android_objects(out: Path, lock: dict, env: dict) -> dict:
    """Compile twice without relying on a historical ROM or Android executable."""
    ndk = PROJECT / "toolchain/local/controller-r27d/toolchains/llvm/prebuilt/windows-x86_64"
    compiler = checked_path(ndk / "bin/clang++.exe", lock["aarch64_clang_sha256"])
    staged = out / "headers"
    staged.mkdir()
    n = headers(PROJECT / "toolchain/local/controller-aosp-headers-2df3781.tar.gz", staged)
    flags = [compiler, "--target=aarch64-linux-android32", "-std=c++20", "-O2", "-Wall", "-Wextra",
             "-Werror", "-fPIC", "-nostdinc++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
             "-ffile-prefix-map=" + str(HERE) + "=/vrx-imu-rotation-test",
             "-isystem", staged / "external/libcxx/include", "-c", HERE / "probe_aarch64.cpp"]
    objects = []
    for name in ("imu-rotation-a.o", "imu-rotation-b.o"):
        target = out / name
        run([*flags, "-o", target], out, env)
        data = regular(target).read_bytes()
        require(len(data) >= 20 and data[:6] == b"\x7fELF\x02\x01"
                and struct.unpack_from("<HH", data, 16) == (1, 183), "Unexpected ELF target object")
        objects.append(data)
    require(objects[0] == objects[1], "Independent target object builds differ")
    return {"object_bytes": len(objects[0]), "object_sha256": sha256(objects[0]).hexdigest(),
            "two_builds_identical": True, "public_headers_staged": n, "target_executed": False}


def windows_fixture(sdk: Path, out: Path, lock: dict, env: dict) -> dict:
    """Run only the Windows test program with synthetic matrices and vectors."""
    sdk = sdk.absolute()
    msvc = sdk / "msvc2022/VC/Tools/MSVC/14.44.35207"
    kit = sdk / "WindowsKits/10"
    compiler = checked_path(sdk / "msvc2022/VC/Tools/Llvm/x64/bin/clang++.exe", lock["host_clang_sha256"])
    linker = checked_path(msvc / "bin/Hostx64/x64/link.exe", lock["host_linker_sha256"])
    includes = [msvc / "include",
                *[kit / "Include/10.0.22621.0" / part for part in ("ucrt", "shared", "um")]]
    obj, exe = out / "imu-rotation-host.obj", out / "imu-rotation-host.exe"
    run([compiler, "--no-default-config", "--target=x86_64-pc-windows-msvc",
         "-fms-compatibility-version=19.44", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-O2",
         "-D_CRT_USE_BUILTIN_OFFSETOF", "-nostdinc++",
         *[token for path in includes for token in ("-isystem", path)],
         "-c", HERE / "test_rotation.cpp", "-o", obj], out, env)
    libs = [msvc / "lib/x64", kit / "Lib/10.0.22621.0/ucrt/x64", kit / "Lib/10.0.22621.0/um/x64"]
    run([linker, "/NOLOGO", "/INCREMENTAL:NO", "/BREPRO", f"/OUT:{exe}",
         *[f"/LIBPATH:{path}" for path in libs], obj,
         "libcpmt.lib", "libcmt.lib", "libvcruntime.lib", "libucrt.lib", "kernel32.lib"], out, env)
    passed = run([exe], out, env)
    require(passed == "PASS identity and 90-degree rotation; reject reflection, shear, scaling, NaN; isolate float overflow",
            "Synthetic host scenarios did not all pass")
    return {"status": "synthetic_pass", "checks": passed, "executable_sha256": sha_file(exe)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--sdk-root", type=Path, required=True,
                        help="Pinned Windows SDK tree for running the synthetic fixture")
    args = parser.parse_args()
    try:
        lock, out = source_gate(), fresh_out(args.run_id)
        out.mkdir(parents=True, exist_ok=False)
        env = environment(out)
        receipt = {
            "status": "pure_v336_imu_rotation_test_only_verified",
            "source_slices": lock["source_slices"],
            "android": android_objects(out, lock, env), "windows": windows_fixture(args.sdk_root, out, lock, env),
            "historical_library_and_b_base_reference": lock["historical_and_current_file_identity"],
            "function_body_equal_to_readback_elf": False,
            "full_imu_library_rebuilt": False, "release_ready": False,
            "device_access": False, "sensor_access": False, "calibration_access": False,
            "old_output_input": False, "firmware_input": False,
        }
        with (out / "receipt.json").open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt, indent=2))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"IMU rotation fixture refused: {exc}\n")


if __name__ == "__main__":
    main()
