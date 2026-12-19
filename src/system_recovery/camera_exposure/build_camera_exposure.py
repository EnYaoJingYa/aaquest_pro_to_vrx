"""Compile the original pure stereo exposure request validator, without camera I/O."""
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


def source_check() -> dict:
    lock = json.loads(regular(HERE / "source-lock.json").read_text(encoding="utf-8"))
    candidate = checked_path(HERE / "exposure_exact.h", lock["wrapper_sha256"]).read_bytes()
    ranges = {
        "conversion_sha256": br"^int EncodeVrx1154IotExposure\([\s\S]+?^\}\r?\n\r?\n",
        "scaling_constant_sha256": br"^constexpr double kVrx1154UnityGainIso = [^\n]+\n",
        "source_request_declaration_sha256": br"^struct MetaExposureGainPair[^\n]+\nstruct MetaExposureGainRequest \{[\s\S]*?^\};\r?\n",
        "target_request_declaration_sha256": br"^struct QvrNativeExposureGain[^\n]+\n",
    }
    for label, pattern in ranges.items():
        found = re.search(pattern, candidate, re.M)
        require(found is not None and sha256(found.group()).hexdigest() == lock[label],
                "Original source section hash mismatch: " + label)
    for name, expected in lock["fixtures"].items():
        checked_path(HERE / name, expected)
    return lock


def fresh_out(name: str) -> Path:
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name) is not None, "Invalid run identifier")
    path = PROJECT / "out/system_recovery/camera_exposure" / name
    for item in reversed((path, *path.parents)):
        if item.exists() or item.is_symlink():
            require(item.is_dir() and not item.is_symlink()
                    and not getattr(item.lstat(), "st_file_attributes", 0) & 0x400, "Unsafe output directory")
    require(path.resolve().is_relative_to(PROJECT / "out") and not path.exists(), "Output must be fresh")
    return path


def build_target(out: Path, lock: dict, env: dict) -> dict:
    ndk = PROJECT / "toolchain/local/controller-r27d/toolchains/llvm/prebuilt/windows-x86_64"
    compiler = checked_path(ndk / "bin/clang++.exe", lock["aarch64_clang_sha256"])
    header_root = out / "headers"
    header_root.mkdir()
    count = headers(PROJECT / "toolchain/local/controller-aosp-headers-2df3781.tar.gz", header_root)
    args = [compiler, "--target=aarch64-linux-android32", "-std=c++20", "-Wall", "-Wextra", "-Werror",
            "-O2", "-fPIC", "-nostdinc++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
            "-ffile-prefix-map=" + str(HERE) + "=/vrx-src",
            "-isystem", header_root / "external/libcxx/include", "-c", HERE / "probe_aarch64.cpp"]
    objects = []
    for name in ("exposure-a.o", "exposure-b.o"):
        target = out / name
        run([*args, "-o", target], out, env)
        payload = regular(target).read_bytes()
        require(len(payload) >= 20 and payload[:6] == b"\x7fELF\x02\x01"
                and struct.unpack_from("<HH", payload, 16) == (1, 183),
                "Unexpected target object format")
        objects.append(payload)
    require(objects[0] == objects[1], "AArch64 leaf build is not reproducible")
    return {"bytes": len(objects[0]), "sha256": sha256(objects[0]).hexdigest(),
            "independent_compile_match": True, "extracted_public_header_count": count}


def verify_host(sdk: Path, out: Path, lock: dict, env: dict) -> dict:
    root = sdk.absolute()
    msvc = root / "msvc2022/VC/Tools/MSVC/14.44.35207"
    kit = root / "WindowsKits/10"
    compiler = checked_path(root / "msvc2022/VC/Tools/Llvm/x64/bin/clang++.exe", lock["host_clang_sha256"])
    linker = checked_path(msvc / "bin/Hostx64/x64/link.exe", lock["host_linker_sha256"])
    includes = [msvc / "include",
                *[kit / "Include/10.0.22621.0" / part for part in ("ucrt", "shared", "um")]]
    obj, exe = out / "test-exposure.obj", out / "test-exposure.exe"
    run([compiler, "--no-default-config", "--target=x86_64-pc-windows-msvc",
         "-fms-compatibility-version=19.44", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-O2",
         "-D_CRT_USE_BUILTIN_OFFSETOF", "-nostdinc++",
         *[arg for path in includes for arg in ("-isystem", path)],
         "-c", HERE / "test_exposure.cpp", "-o", obj], out, env)
    libs = [msvc / "lib/x64", kit / "Lib/10.0.22621.0/ucrt/x64", kit / "Lib/10.0.22621.0/um/x64"]
    run([linker, "/NOLOGO", "/INCREMENTAL:NO", "/BREPRO", f"/OUT:{exe}", obj,
         *[f"/LIBPATH:{path}" for path in libs],
         "libcpmt.lib", "libcmt.lib", "libvcruntime.lib", "libucrt.lib", "kernel32.lib"], out, env)
    result = run([exe], out, env)
    require(result.startswith("PASS paired conversion"), "Synthetic checks did not finish")
    return {"status": "synthetic_cases_passed", "receipt": result, "exe_sha256": sha_file(exe)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--sdk-root", type=Path, help="Optional pinned host test toolkit")
    args = parser.parse_args()
    try:
        lock, out = source_check(), fresh_out(args.run_id)
        out.mkdir(parents=True, exist_ok=False)
        env = environment(out)
        receipt = {
            "status": "pure_stereo_exposure_validation_leaf_built",
            "historical_exact_source": lock["conversion_sha256"],
            "current_backend_symbol_observation": lock["current_backend_symbol_observation"],
            "current_backend_body_equivalent": False,
            "target": build_target(out, lock, env),
            "host": verify_host(args.sdk_root, out, lock, env) if args.sdk_root else {"status": "not_run"},
            "reads_camera": False, "reads_calibration": False, "device_access": False,
            "historic_binary_input": False, "full_camera_backend_built": False, "release_ready": False,
        }
        with (out / "receipt.json").open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt, indent=2))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(2, f"Exposure leaf build refused: {error}\n")


if __name__ == "__main__":
    main()
