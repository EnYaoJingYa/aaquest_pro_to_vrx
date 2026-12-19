"""Build the existing coordinate/head bridge with only project-local tools.

This is a new dynamic-libc++ linkage candidate, not a deployed V365 binary.
It reads no firmware, calibration, devices, historic products, or backups.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess

SOURCE_HASHES = {
    "vrx_space_bridge.cpp": "835b1a330b973dc078b2dcf7d32703ac56f5be34d3ec63cb86ad51c32f88bfe3",
    "vrx_space_bridge.h": "79629a3c4961b8d03fe0cda43a52b3cb4993b85c2f078f1878b6b85a5305dfcc",
    "vrx_qvr_head.cpp": "9895c3be4bbd4d536d0aa46b2cfe12da636fbd9ce8f77be0b34089aa1079f904",
    "vrx_qvr_head.h": "34e7dc195c466b658d9ec35f1b0601f602420374198785fbb010839acc90f424",
    "vrx_quest_head_region.h": "46353d094b9c02c209377bb08d95afec375e1e2f1a028f85ce13b3cd3164b846",
    "vrx_controller_alignment.h": "cb1e44271789183ab82681da935b12d985850227d8508c00ebc3d8a31c66f4c4",
    "include/openxr/openxr.h": "d8bc0c759dbecfbd29901418f809d919f2d1ab6c710ab5fdf5205766fb92910b",
    "include/openxr/openxr_platform_defines.h": "59a5369c34013beeea505aa0465768acad558ac016bab3320780e2a653a07bfb",
}
HELPER_HASH = "7aad29b126e736a155e86862e646828ba37d9a963bfac36f5b3e631400fe1df2"


def build(name: str) -> dict:
    """Compile locked source in a fresh directory and inspect its ELF."""
    if not re.fullmatch(r"space-bridge-[a-z0-9-]{1,32}", name):
        raise ValueError("Run name must be space-bridge-<lowercase suffix>")
    project = Path(__file__).resolve().parents[2]
    helper_path = project / "src/system_vendor_rebuild/build_display_check.py"
    if hashlib.sha256(helper_path.read_bytes()).hexdigest() != HELPER_HASH:
        raise ValueError("Reviewed build-helper digest changed")
    spec = importlib.util.spec_from_file_location("reviewed_build_helpers", helper_path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    sources = {p: helper.checked_file(project, project / "src/system" / p, h)
               for p, h in SOURCE_HASHES.items()}
    local = project / "toolchain/local"
    tools = local / "controller-r27d/toolchains/llvm/prebuilt/windows-x86_64/bin"
    toolchain_lock = helper.checked_file(project,
        project / "src/system-ext/controller-local-toolchain-lock.json",
        "11edae622d7458cf3f468136d382f9606bd50be28737307e8ffabc314aefa16c")
    ndk_lock = json.loads(toolchain_lock.read_text(encoding="utf-8"))["ndk"]
    if ndk_lock["root"] != "toolchain/local/controller-r27d":
        raise ValueError("Unexpected toolchain root")
    ndk_root = project / ndk_lock["root"]
    for item in ndk_lock["files"]:
        helper.checked_file(project, ndk_root / item["path"], item["sha256"])
    expected_files = {item["path"] for item in ndk_lock["files"]}
    actual_files = {p.relative_to(ndk_root).as_posix() for p in ndk_root.rglob("*") if p.is_file()}
    allowed_camera_runtime = {
        "toolchains/llvm/prebuilt/windows-x86_64/sysroot/usr/lib/aarch64-linux-android/32/crtbegin_so.o":
            "bebf9819c33047a4f32430adb255f278a6dec07269b0a0dd750339fa4dea40d6",
        "toolchains/llvm/prebuilt/windows-x86_64/sysroot/usr/lib/aarch64-linux-android/32/crtend_so.o":
            "60ac71634f21a7b2ba70e0c60deaaeee2058f4aa06b7000dc63677771a87c3b6",
        "toolchains/llvm/prebuilt/windows-x86_64/sysroot/usr/lib/aarch64-linux-android/32/libandroid.so":
            "45a87cdb9977b1229aa6f1c78a8a0d802add043503639f38b7b2b611daacd80f",
    }
    unexpected_files = actual_files - expected_files - set(allowed_camera_runtime)
    if unexpected_files or not expected_files.issubset(actual_files):
        raise ValueError("Unexpected NDK file inventory")
    for relative, digest in allowed_camera_runtime.items():
        if relative in actual_files:
            helper.checked_file(project, ndk_root / relative, digest)
    for tool, digest in helper.TOOLS.items():
        helper.checked_file(project, tools / tool, digest)
    crt_dir = local / "system-bridge-crt32"
    crt_hashes = {"crtbegin_so.o": "bebf9819c33047a4f32430adb255f278a6dec07269b0a0dd750339fa4dea40d6",
                  "crtend_so.o": "60ac71634f21a7b2ba70e0c60deaaeee2058f4aa06b7000dc63677771a87c3b6"}
    for file, digest in crt_hashes.items():
        helper.checked_file(project, crt_dir / file, digest)
    headers = helper.checked_file(project, local / "controller-aosp-headers-2df3781.tar.gz",
                                  helper.HEADERS_SHA256)
    link = helper.checked_file(project, local / "controller-vndk30-link/libc++.so",
                               helper.LIBRARIES["libc++.so"])
    root = project / "out/system_recovery"
    for folder in (project / "out", root):
        if folder.exists() and (folder.is_symlink() or folder.stat().st_file_attributes & 0x400):
            raise ValueError("Output reparse point")
    output = root / name
    if output.exists():
        raise ValueError("Fresh output required")
    stage = output / "stage"
    stage.mkdir(parents=True, exist_ok=False)
    for relative, source in sources.items():
        target = stage / "source" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    header_count = helper.extract_headers(headers, stage)
    (stage / "libc++.so").write_bytes(link.read_bytes())
    includes = [argument for part in helper.INCLUDE_DIRS
                for argument in ("-isystem", str(stage / part))]
    destination = output / "libvrx_space_bridge.so"
    command = [str(tools / "clang++.exe"), "--target=aarch64-linux-android32",
               "-B" + str(crt_dir), "-std=c++20", "-O2", "-fPIC", "-shared", "-Wall", "-Wextra", "-Werror",
               "-nostdinc++", "-nostdlib++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
               *includes, "-I", str(stage / "source/include"), "-L.",
               str(stage / "source/vrx_space_bridge.cpp"), str(stage / "source/vrx_qvr_head.cpp"),
               "-l:libc++.so", "-Wl,--no-undefined", "-Wl,-soname,libvrx_space_bridge.so",
               "-o", str(destination)]
    environment = os.environ.copy()
    for key in ("CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "OBJC_INCLUDE_PATH",
                "LIBRARY_PATH", "COMPILER_PATH", "GCC_EXEC_PREFIX", "INCLUDE", "LIB", "LIBPATH",
                "SDKROOT", "CL", "_CL_", "CCC_OVERRIDE_OPTIONS"):
        environment.pop(key, None)
    windows = os.environ.get("SystemRoot", r"C:\Windows")
    environment.update(PATH=os.pathsep.join([str(tools), str(Path(windows) / "System32"), windows]),
                       TEMP=str(stage), TMP=str(stage))
    subprocess.run(command, cwd=stage, env=environment, check=True, timeout=120)
    details = subprocess.run([str(tools / "llvm-readelf.exe"), "-h", "-d", str(destination)],
                             capture_output=True, text=True, check=True, timeout=30).stdout
    needed = re.findall(r"Shared library: \[([^]]+)\]", details)
    if ("ELF64" not in details or "AArch64" not in details or "DYN" not in details
            or "[libvrx_space_bridge.so]" not in details
            or set(needed) - {"libc++.so", "libm.so", "libc.so", "libdl.so"}):
        raise ValueError("Unexpected ELF properties/dependencies")
    result = {"status": "compiled_candidate_not_deployed",
              "bytes": destination.stat().st_size,
              "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
              "source_sha256": SOURCE_HASHES, "helper_sha256": HELPER_HASH,
              "headers_sha256": helper.HEADERS_SHA256, "header_count": header_count,
              "ndk_locked_files": len(ndk_lock["files"]),
              "tools_sha256": helper.TOOLS, "crt_sha256": crt_hashes, "link_libcxx_sha256": helper.LIBRARIES["libc++.so"],
              "needed": needed, "source_semantics_changed": False,
              "linkage": "AOSP libc++ shared; differs from previous static-libc++ script",
              "images_built": False, "historic_or_readback_build_input": False,
              "calibration_input": False, "device_run": False,
              "runtime_abi_verified": False, "exact_current_image_match": False}
    (output / "verification.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", required=True)
    build(parser.parse_args().run_name)
