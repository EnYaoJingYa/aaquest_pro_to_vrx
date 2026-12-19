"""Rebuild the V365 controller-session ELF without installing/running it."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess


def digest(path):
    with path.open("rb") as file:
        sha = hashlib.sha256()
        for chunk in iter(lambda: file.read(2**20), b""):
            sha.update(chunk)
    return sha.hexdigest()


def check(path, expected):
    if digest(path) != expected:
        raise ValueError(f"Input hash mismatch: {path.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", default="controller-session-local")
    args = parser.parse_args()
    if not re.fullmatch(r"controller-session-local(?:-[a-z0-9-]{1,24})?", args.run_name):
        raise ValueError("Invalid fresh output name")
    here = Path(__file__).resolve().parent
    project = here.parents[2]
    local = project / "toolchain/local"
    llvm = local / "controller-r27d/toolchains/llvm/prebuilt/windows-x86_64"
    overlay = local / "odm-controller-session-r27d"
    output = project / "out/odm" / args.run_name
    for path in (llvm, overlay, output):
        if not path.resolve().is_relative_to(project):
            raise ValueError(f"Path resolves outside the project: {path.name}")
    sources = {
        "vrx_controller_session.cpp": "6d906a1f9b61b470deb1537a97031aadbabfcdd8c05efe536f3a873a5b3ad932",
        "vrx_tracking_session.h": "4c2f82d4f8b1a942f0b0b74a7ed2f7ab9a63873e7cdd2442818d3c5d024ed54a",
        "vrx_qvr_head.cpp": "9895c3be4bbd4d536d0aa46b2cfe12da636fbd9ce8f77be0b34089aa1079f904",
        "vrx_qvr_head.h": "34e7dc195c466b658d9ec35f1b0601f602420374198785fbb010839acc90f424",
    }
    for name, sha in sources.items():
        check(here / name, sha)
    for name, sha in {
        "clang++.exe": "b6845879b76d45704bb805178b358f41c1d8562f1f8603256700e752869bceab",
        "ld.lld.exe": "f6ac5b7aabb1798955fefe126b1604c949c0d8c135741e3a7cbf06e1b37cfb51",
        "llvm-readelf.exe": "cf388203d30c2b5aa5cb3b274d128ed76c54aeb6f075ab3c3431897abcaf8da3",
    }.items():
        check(llvm / "bin" / name, sha)
    lock = json.loads((here / "ndk-overlay.lock.json").read_text(encoding="utf-8"))
    if lock["version"] != "27.3.13750724":
        raise ValueError("Unexpected Android NDK revision")
    for item, sha in lock["files"].items():
        path = overlay / item
        if not path.resolve().is_relative_to(overlay.resolve()):
            raise ValueError("NDK overlay path escapes its directory")
        check(path, sha)
    output.mkdir(parents=True, exist_ok=False)
    work = output / "tmp"
    work.mkdir()
    binary = output / "vrx-controller-session"
    env = os.environ.copy()
    env.update(TMP=str(work), TEMP=str(work))
    libs = overlay / "sysroot/usr/lib/aarch64-linux-android"
    # The common NDK has CRT/Bionic/Clang resources; use the overlay only for missing libc++/liblog.
    flags = [
        "--target=aarch64-linux-android32", "-std=c++17", "-O2", "-Wall", "-Wextra",
        "-Werror", "-static-libstdc++", "-nostdinc++",
        "-isystem", str(overlay / "sysroot/usr/include/c++/v1"),
        f"-L{libs / '32'}", f"-L{libs}",
    ]
    subprocess.run([
        str(llvm / "bin/clang++.exe"), *flags,
        str(here / "vrx_controller_session.cpp"), str(here / "vrx_qvr_head.cpp"),
        "-ldl", "-llog", "-o", str(binary),
    ], cwd=work, env=env, check=True, timeout=120)
    readelf = subprocess.run([
        str(llvm / "bin/llvm-readelf.exe"), "-h", "-l", "-d", str(binary)
    ], capture_output=True, text=True, check=True, timeout=30).stdout
    needed = re.findall(r"Shared library: \[([^]]+)\]", readelf)
    stack = next((line for line in readelf.splitlines() if "GNU_STACK" in line), "")
    if ("ELF64" not in readelf or "AArch64" not in readelf or " RW " not in stack
            or needed != ["libdl.so", "liblog.so", "libm.so", "libc.so"]):
        raise ValueError("ELF architecture, stack or link dependencies differ")
    rebuilt = digest(binary)
    known = "426104b6f468468ed39c135400e58085a0506c7700309117a92abee47cf14cab"
    record = {
        "status": "byte_exact" if rebuilt == known else "compiled_not_byte_exact",
        "sha256": rebuilt, "v365_reference_sha256": known, "bytes": binary.stat().st_size,
        "architecture": "AArch64 ELF64", "needed": needed, "sdk": "r27d Android API 32",
        "device_run": False,
    }
    report = json.dumps(record, indent=2) + "\n"
    (output / "verification.json").write_text(report, encoding="utf-8")
    print(report)
    return 0 if rebuilt == known else 2


if __name__ == "__main__":
    raise SystemExit(main())