"""Rebuild the ordinary installed-display check, offline and project-local only.

This builds a diagnostic ELF, not a SYSTEM/VENDOR image. It never runs that ELF,
loads a device library, changes refresh rate, or changes any ROM or device.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
from typing import Any

SOURCE_SHA256 = "beae25d6d4af3ede1071c4ab9fc5c3257b2426f24489fd334b1cac67b9741fc7"
HEADERS_SHA256 = "0e8fd006ebc7ef474954a16554e04070dd8159c5ed50f4a8d3b2f78e8239e8ab"
REFERENCE_SHA256 = "6d193dcbb08aa4218ca2f4a0ba073b00c7774b14a5bb04451901d4de92403eee"
INCLUDE_DIRS = (
    "external/libcxx/include",
    "out/soong/.intermediates/system/libhidl/transport/base/1.0/android.hidl.base@1.0_genc++_headers/gen",
    "out/soong/.intermediates/system/libhidl/transport/manager/1.0/android.hidl.manager@1.0_genc++_headers/gen",
    "system/core/libcutils/include", "system/core/libutils/include", "system/libbase/include",
    "system/libfmq/base", "system/libhidl/base/include", "system/libhidl/transport/include",
    "system/libhwbinder/include", "system/logging/liblog/include_vndk",
)
TOOLS = {
    "clang++.exe": "b6845879b76d45704bb805178b358f41c1d8562f1f8603256700e752869bceab",
    "llvm-readelf.exe": "cf388203d30c2b5aa5cb3b274d128ed76c54aeb6f075ab3c3431897abcaf8da3",
    "ld.lld.exe": "f6ac5b7aabb1798955fefe126b1604c949c0d8c135741e3a7cbf06e1b37cfb51",
}
LIBRARIES = {
    "libhidlbase.so": "7bfbd57ee8afbde1c1be2ff7a710a56afad1e7f4e6501660d8074c8e8493aba5",
    "libc++.so": "c11b1dde676a67cfbc27c8f3c47a5132959e477a12b96f23bb1fb09d66f40dd9",
}


def checked_file(project: Path, path: Path, expected: str) -> Path:
    """Read only a project-contained regular file matching its known digest."""
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(project) or not resolved.is_file():
        raise ValueError(f"Input is not a project-local regular file: {path.name}")
    current = path
    while current != project:
        if current.is_symlink() or (current.stat().st_file_attributes & 0x400):
            raise ValueError(f"Reparse-point input is not allowed: {current.name}")
        current = current.parent
    digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
    if digest != expected:
        raise ValueError(f"Input digest mismatch: {path.name}")
    return resolved


def extract_headers(archive: Path, stage: Path) -> int:
    """Extract only regular, bounded AOSP headers; never archive links."""
    count = 0
    prefixes = tuple(part + "/" for part in INCLUDE_DIRS)
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if not member.name.startswith(prefixes):
                continue
            if member.isdir():
                continue
            path = PurePosixPath(member.name)
            if (not member.isfile() or path.is_absolute() or ".." in path.parts
                    or "\\" in member.name or ":" in member.name or member.size > 8 * 1024 * 1024):
                raise ValueError("Unsafe AOSP header archive member")
            destination = stage.joinpath(*path.parts)
            if not destination.resolve().is_relative_to(stage):
                raise ValueError("Archive output escaped staging")
            destination.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise ValueError("Missing header bytes")
            with source, destination.open("xb") as target:
                shutil.copyfileobj(source, target)
            count += 1
    if count == 0:
        raise ValueError("AOSP header set is empty")
    return count


def build(run_name: str) -> dict[str, Any]:
    """Compile the reviewed source without legacy imports or image access."""
    if not re.fullmatch(r"display-check-[a-z0-9-]{1,32}", run_name):
        raise ValueError("Run name must be display-check-<lowercase suffix>")
    source_dir = Path(__file__).resolve().parent
    project = source_dir.parents[1]
    local = project / "toolchain/local"
    tools = local / "controller-r27d/toolchains/llvm/prebuilt/windows-x86_64/bin"
    source = checked_file(project, source_dir / "test_vrx_meta_display.cpp", SOURCE_SHA256)
    headers = checked_file(project, local / "controller-aosp-headers-2df3781.tar.gz", HEADERS_SHA256)
    for name, expected in TOOLS.items():
        checked_file(project, tools / name, expected)
    links = {name: checked_file(project, local / "controller-vndk30-link" / name, expected)
             for name, expected in LIBRARIES.items()}
    output_root = project / "out/system_vendor_rebuild"
    output = output_root / run_name
    if output.exists() or not output.resolve().is_relative_to(project / "out"):
        raise ValueError("Output exists or is outside the scoped output directory")
    for path in (project / "out", output_root):
        if path.exists() and (path.is_symlink() or path.stat().st_file_attributes & 0x400):
            raise ValueError("Output reparse points are not permitted")
    stage = output / "staging"
    stage.mkdir(parents=True, exist_ok=False)
    header_count = extract_headers(headers, stage)
    for name, path in links.items():
        (stage / name).write_bytes(path.read_bytes())
    destination = output / "meta_display_check"
    includes = [argument for part in INCLUDE_DIRS for argument in ("-isystem", str(stage / part))]
    command = [
        str(tools / "clang++.exe"), "--target=aarch64-linux-android32", "-std=c++20", "-O2",
        "-Wall", "-Wextra", "-Werror", "-nostdinc++", "-nostdlib++",
        "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H", *includes, "-L.",
        str(source), "-l:libc++.so", "-lhidlbase", "-ldl", "-Wl,--no-undefined", "-o", str(destination),
    ]
    environment = os.environ.copy()
    for variable in ("CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "OBJC_INCLUDE_PATH",
                     "LIBRARY_PATH", "COMPILER_PATH", "GCC_EXEC_PREFIX", "INCLUDE", "LIB", "LIBPATH",
                     "SDKROOT", "CL", "_CL_"):
        environment.pop(variable, None)
    windows = os.environ.get("SystemRoot", r"C:\Windows")
    environment["PATH"] = os.pathsep.join([str(tools), str(Path(windows) / "System32"), windows])
    environment.update(TEMP=str(stage), TMP=str(stage))
    subprocess.run(command, cwd=stage, env=environment, check=True, timeout=120)
    dynamic = subprocess.run([str(tools / "llvm-readelf.exe"), "-h", "-l", "-d", str(destination)],
                             check=True, capture_output=True, text=True, timeout=30).stdout
    needed = re.findall(r"Shared library: \[([^]]+)\]", dynamic)
    if ("AArch64" not in dynamic or "ELF64" not in dynamic
            or sorted(needed) != sorted(["libc++.so", "libhidlbase.so", "libdl.so", "libm.so", "libc.so"])):
        raise ValueError("Unexpected ELF architecture or dynamic dependencies")
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    result = {
        "schema": 1,
        "target": "meta_display_check",
        "status": "byte_exact_diagnostic" if digest == REFERENCE_SHA256 else "compiled_diagnostic_not_byte_exact",
        "bytes": destination.stat().st_size,
        "sha256": digest,
        "reference_sha256": REFERENCE_SHA256,
        "reference_used_as_build_input": False,
        "source_sha256": SOURCE_SHA256,
        "aosp_header_count": header_count,
        "needed": needed,
        "compile_only": True,
        "system_image_built": False,
        "vendor_image_built": False,
        "device_run": False,
        "abi_runtime_verified": False,
        "scope": "Ordinary query/check source target only; not the modified composer or full ROM recipe",
    }
    (output / "verification.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", default="display-check-first")
    arguments = parser.parse_args()
    result = build(arguments.run_name)
    raise SystemExit(0 if result["sha256"] == REFERENCE_SHA256 else 2)
