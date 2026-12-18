"""Compile recovered camera core from project-local sources, never a complete backend."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import subprocess
import tarfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PREFIXES = (
    "external/libcxx/include",
    "out/soong/.intermediates/system/libhidl/transport/base/1.0/android.hidl.base@1.0_genc++_headers/gen",
    "out/soong/.intermediates/system/libhidl/transport/manager/1.0/android.hidl.manager@1.0_genc++_headers/gen",
    "system/core/libcutils/include", "system/core/libutils/include",
    "system/libbase/include", "system/libfmq/base", "system/libhidl/base/include",
    "system/libhidl/transport/include", "system/libhwbinder/include",
    "system/logging/liblog/include_vndk", "system/libfmq/include",
    "system/core/libsystem/include", "hardware/libhardware/include",
    "system/media/camera/include", "frameworks/native/opengl/include",
)
HEADER_SHA = "0e8fd006ebc7ef474954a16554e04070dd8159c5ed50f4a8d3b2f78e8239e8ab"

def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def confined(path: Path) -> Path:
    """Reject path escape, symlinks and NTFS reparse points before I/O."""
    full = path.absolute()
    if not full.is_relative_to(REPO):
        raise ValueError("Path outside this project")
    for item in (REPO, *[REPO.joinpath(*full.relative_to(REPO).parts[:i])
                         for i in range(1, len(full.relative_to(REPO).parts)+1)]):
        if item.exists() and (item.is_symlink() or
                              getattr(item.lstat(), "st_file_attributes", 0) & 0x400):
            raise ValueError("Reparse point not allowed")
    if full.resolve().is_relative_to(REPO.resolve()) is False:
        raise ValueError("Resolved path outside this project")
    return full

def source_paths() -> list[Path]:
    lock = json.loads((HERE / "source-lock.json").read_text(encoding="utf-8"))
    rows = lock["files"]
    if len({r["path"].casefold() for r in rows}) != len(rows):
        raise ValueError("Duplicate source")
    paths = []
    for row in rows:
        if Path(row["path"]).name != row["path"]:
            raise ValueError("Non-flat source name")
        path = confined(HERE / row["path"])
        if path.stat().st_size != row["bytes"] or digest(path) != row["sha256"]:
            raise ValueError("Recovered source digest mismatch: " + row["path"])
        paths.append(path)
    return paths

def archive_target(name: str, directory: Path) -> Path:
    relative = PurePosixPath(name)
    if (relative.is_absolute() or ".." in relative.parts or "\\" in name or ":" in name
            or not relative.parts):
        raise ValueError("Unsafe archive entry")
    return confined(directory.joinpath(*relative.parts))

def headers(archive_path: Path, directory: Path) -> int:
    if digest(archive_path) != HEADER_SHA:
        raise ValueError("Unexpected platform headers")
    count, seen = 0, set()
    with tarfile.open(archive_path, "r:gz") as archive:
        for entry in archive:
            if not entry.name.startswith(tuple(prefix + "/" for prefix in PREFIXES)):
                continue
            if entry.isdir():
                continue
            if not entry.isfile():
                raise ValueError("Nonregular header entry")
            target = archive_target(entry.name, directory)
            if entry.name.casefold() in seen:
                raise ValueError("Duplicate header entry")
            seen.add(entry.name.casefold())
            target.parent.mkdir(parents=True, exist_ok=True)
            stream = archive.extractfile(entry)
            if stream is None:
                raise ValueError("Header has no data")
            with stream, target.open("xb") as output:
                shutil.copyfileobj(stream, output)
            count += 1
    return count

def check_object(path: Path) -> dict:
    with path.open("rb") as f:
        data = f.read(20)
    if (data[:6] != b"\x7fELF\x02\x01" or len(data) != 20
            or struct.unpack("<HH", data[16:20]) != (1, 183)):
        raise ValueError("Not an AArch64 relocatable ELF")
    return {"file": path.name, "bytes": path.stat().st_size, "sha256": digest(path),
            "elf_class": 64, "machine": "AArch64", "type": "relocatable"}

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.run_id):
        parser.error("run-id must be a simple name")
    output = confined(REPO / "out/camera_core_recovery" / args.run_id)
    if output.exists():
        parser.error("output exists; choose a fresh run-id")
    paths = source_paths()
    # Reuse the already pinned project NDK, not old firmware or source directories.
    lock = json.loads((HERE.parent / "controller-local-toolchain-lock.json").read_text(encoding="utf-8"))
    ndk = confined(REPO / lock["ndk"]["root"])
    for row in lock["ndk"]["files"]:
        path = confined(ndk / row["path"])
        if path.stat().st_size != row["bytes"] or digest(path) != row["sha256"]:
            raise ValueError("NDK file mismatch: " + row["path"])
    compiler = confined(ndk / "toolchains/llvm/prebuilt/windows-x86_64/bin/clang++.exe")
    archive = confined(REPO / "toolchain/local/controller-aosp-headers-2df3781.tar.gz")
    output.mkdir(parents=True)
    staging = output / "headers"
    staging.mkdir()
    header_count = headers(archive, staging)
    includes = [arg for prefix in PREFIXES for arg in ("-isystem", str(staging / prefix))]
    options = ["--target=aarch64-linux-android32", "-std=c++20", "-O2", "-Wall",
               "-Wextra", "-Werror", "-fno-rtti", "-nostdinc++", "-fPIC",
               "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
               "-ffile-prefix-map=" + str(HERE) + "=/vrx-rom",
               "-ffile-prefix-map=" + str(staging) + "=/vrx-build",
               "-I", str(HERE), *includes]
    result = {"status": "incomplete", "full_backend": False, "release": False,
              "package": False, "readback_used": False, "device_operations": [],
              "source_count": len(paths), "header_count": header_count, "objects": [],
              "blocked_units": ["platform", "calibration", "color bridge", "camera service"],
              "blocker": "Full link requires factory calibration/head generated headers and verified native transport closure; no replacement values supplied."}
    try:
        for source in paths:
            if source.suffix not in (".cpp", ".S"):
                continue
            target = output / (source.stem + ".o")
            command = [str(compiler), *options, "-c", str(source), "-o", str(target)]
            if source.suffix == ".S":
                command = [str(compiler), "--target=aarch64-linux-android32", "-c",
                           str(source), "-o", str(target)]
            run = subprocess.run(command, cwd=output, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=120)
            (output / (source.stem + ".stdout.txt")).write_text(run.stdout, encoding="utf-8")
            (output / (source.stem + ".stderr.txt")).write_text(run.stderr, encoding="utf-8")
            if run.returncode:
                raise RuntimeError("Compile failed: " + source.name)
            result["objects"].append(check_object(target))
        result["status"] = "camera_core_objects_compiled_only"
    finally:
        (output / "result.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "objects": len(result["objects"]),
                      "full_backend": False, "output": str(output)}))

if __name__ == "__main__":
    main()
