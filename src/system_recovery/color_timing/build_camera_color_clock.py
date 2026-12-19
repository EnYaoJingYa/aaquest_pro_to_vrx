"""Build the isolated dual-color clock leaf and optionally verify it on Windows."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
CORE = PROJECT / "src/system_ext/camera_core_recovery"
sys.path.insert(0, str(CORE))
from build_camera_core import headers
sys.path.insert(0, str(HERE.parent))
from build_stock_ui_subset import regular, require, sha_file

LOCK = HERE / "source-lock.json"
SOURCE_PROLOGUE = (
    b'#pragma once\n#include "vrx_qvr_camera.h"\n'
    b'#include "vrx_sensor_time.h"\nnamespace vrx {\n'
)
SOURCE_END = b"}\n"
REPARSE_POINT = 0x400


def checked_path(path: Path, expected: str) -> Path:
    require(sha_file(path) == expected, "SHA-256 mismatch: " + path.name)
    return path


def validate_sources() -> dict:
    lock = json.loads(regular(LOCK).read_text(encoding="utf-8"))
    header = HERE / "color_clock_exact.h"
    raw = checked_path(header, lock["wrapper_sha256"]).read_bytes()
    require(raw.startswith(SOURCE_PROLOGUE) and raw.endswith(SOURCE_END),
            "Source wrapper changed")
    body = raw[len(SOURCE_PROLOGUE):-len(SOURCE_END)]
    require(sha256(body).hexdigest() == lock["historical_slice_sha256"], "Exact source range changed")
    for name in ("vrx_qvr_camera.h", "vrx_sensor_time.h"):
        checked_path(CORE / name, lock["dependencies"][name])
    for name in ("test_color_clock.cpp", "probe_aarch64.cpp", "host_clock_compat.h"):
        checked_path(HERE / name, lock["fixtures"][name])
    return lock


def fresh_run(name: str) -> Path:
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name) is not None, "Invalid run identifier")
    out = PROJECT / "out/system_recovery/color_timing" / name
    for path in reversed((out, *out.parents)):
        if path.exists() or path.is_symlink():
            require(path.is_dir() and not path.is_symlink()
                    and not getattr(path.lstat(), "st_file_attributes", 0) & REPARSE_POINT,
                    "Unsafe output path: " + path.name)
    require(out.resolve().is_relative_to(PROJECT / "out") and not out.exists(), "Output must be fresh")
    return out


def environment(out: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key in ("INCLUDE", "LIB", "LIBPATH", "CL", "_CL_", "LINK", "_LINK_", "CPATH",
                "CPLUS_INCLUDE_PATH", "C_INCLUDE_PATH", "LIBRARY_PATH", "CCC_OVERRIDE_OPTIONS"):
        env.pop(key, None)
    env.update(TMP=str(out), TEMP=str(out))
    return env


def run(args: list, out: Path, env: dict) -> str:
    first = Path(args[0]).name
    proc = subprocess.run([str(x) for x in args], cwd=out, env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120)
    require(proc.returncode == 0, f"{first} failed ({proc.returncode}): {proc.stdout}\n{proc.stderr}")
    return proc.stdout.strip()


def target_build(out: Path, lock: dict, env: dict) -> dict:
    ndk = PROJECT / "toolchain/local/controller-r27d/toolchains/llvm/prebuilt/windows-x86_64"
    clang = checked_path(ndk / "bin/clang++.exe", lock["aarch64_clang_sha256"])
    local_headers = out / "headers"
    local_headers.mkdir()
    extract_count = headers(PROJECT / "toolchain/local/controller-aosp-headers-2df3781.tar.gz",
                            local_headers)
    libcxx = local_headers / "external/libcxx/include"
    args = [clang, "--target=aarch64-linux-android32", "-std=c++20", "-Wall", "-Wextra", "-Werror",
            "-O2", "-fPIC", "-nostdinc++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
            "-ffile-prefix-map=" + str(HERE) + "=/vrx-src", "-isystem", libcxx, "-I", CORE,
            "-c", HERE / "probe_aarch64.cpp"]
    fingerprints = []
    for suffix in ("a", "b"):
        obj = out / ("color-clock-" + suffix + ".o")
        run([*args, "-o", obj], out, env)
        data = regular(obj).read_bytes()
        require(len(data) >= 20 and data[:6] == b"\x7fELF\x02\x01"
                and struct.unpack_from("<HH", data, 16) == (1, 183), "Unexpected object machine")
        fingerprints.append({"bytes": len(data), "sha256": sha256(data).hexdigest()})
    require(fingerprints[0] == fingerprints[1], "AArch64 objects were not byte-identical")
    return {"object": fingerprints[0], "independent_compile_match": True,
            "extracted_public_header_count": extract_count, "runtime_verified": False}


def host_verify(sdk: Path, out: Path, lock: dict, env: dict) -> dict:
    sdk = sdk.absolute()
    msvc = sdk / "msvc2022/VC/Tools/MSVC/14.44.35207"
    kit = sdk / "WindowsKits/10"
    clang = checked_path(sdk / "msvc2022/VC/Tools/Llvm/x64/bin/clang++.exe", lock["host_clang_sha256"])
    linker = checked_path(msvc / "bin/Hostx64/x64/link.exe", lock["host_linker_sha256"])
    paths = [msvc / "include",
             *[kit / "Include/10.0.22621.0" / part for part in ("ucrt", "shared", "um")]]
    args = [clang, "--no-default-config", "--target=x86_64-pc-windows-msvc",
            "-fms-compatibility-version=19.44", "-std=c++20", "-Wall", "-Wextra", "-Werror",
            "-O2", "-D_CRT_USE_BUILTIN_OFFSETOF", "-nostdinc++", "-I", CORE,
            "-include", HERE / "host_clock_compat.h",
            *[token for path in paths for token in ("-isystem", path)]]
    obj, exe = out / "test-color-clock.obj", out / "test-color-clock.exe"
    run([*args, "-c", HERE / "test_color_clock.cpp", "-o", obj], out, env)
    libs = [msvc / "lib/x64", kit / "Lib/10.0.22621.0/ucrt/x64", kit / "Lib/10.0.22621.0/um/x64"]
    run([linker, "/NOLOGO", "/INCREMENTAL:NO", "/BREPRO", f"/OUT:{exe}",
         *[f"/LIBPATH:{path}" for path in libs],
         obj, "libcpmt.lib", "libcmt.lib", "libvcruntime.lib", "libucrt.lib", "kernel32.lib"], out, env)
    message = run([exe], out, env)
    require(message.startswith("PASS stereo "), "Missing host synthetic result")
    return {"status": "synthetic_cases_passed", "receipt": message, "exe_sha256": sha_file(exe)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--sdk-root", type=Path, help="Optional pinned Windows SDK for synthetic tests")
    args = parser.parse_args()
    try:
        lock, out = validate_sources(), fresh_run(args.run_id)
        out.mkdir(parents=True, exist_ok=False)
        env = environment(out)
        receipt = {
            "status": "isolated_color_timing_leaf_compiled",
            "historical_slice_sha256": lock["historical_slice_sha256"],
            "aarch64": target_build(out, lock, env),
            "host": host_verify(args.sdk_root, out, lock, env) if args.sdk_root else {"status": "not_run"},
            "reads_frame_buffers": False,
            "reads_calibration": False,
            "device_access": False,
            "full_camera_backend_built": False,
            "release_ready": False,
        }
        with (out / "receipt.json").open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt, indent=2))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(2, f"Color timing verification refused: {error}\n")


if __name__ == "__main__":
    main()
