"""Offline controller build. Does not modify firmware inputs or communicate with the headset."""
from __future__ import annotations
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
OUT = REPO / "out/system_ext/controller"
EXPECTED_NDK = "27.3.13750724"
EXPECTED_HEADERS = "0e8fd006ebc7ef474954a16554e04070dd8159c5ed50f4a8d3b2f78e8239e8ab"
HISTORICAL_TEXT_PREFIX = r"E:\Gao_Ji\ThinkReality_VRX\analysis_quest\rom_v74_vrx\check_vrx_inputs_yfdnxo04"
EXPECTED_BIN = "2c56bca36081c50201320ef03e5a85b159458e13af8bc5092326f64ef880fad5"
PLATFORM_DIRS = (
    "external/libcxx/include",
    "out/soong/.intermediates/system/libhidl/transport/base/1.0/android.hidl.base@1.0_genc++_headers/gen",
    "out/soong/.intermediates/system/libhidl/transport/manager/1.0/android.hidl.manager@1.0_genc++_headers/gen",
    "system/core/libcutils/include", "system/core/libutils/include",
    "system/libbase/include", "system/libfmq/base", "system/libhidl/base/include",
    "system/libhidl/transport/include", "system/libhwbinder/include",
    "system/logging/liblog/include_vndk", "system/libfmq/include",
    "system/core/libsystem/include", "hardware/libhardware/include",
)
VNDK_LIBS = {
    "libhidlbase.so": "7bfbd57ee8afbde1c1be2ff7a710a56afad1e7f4e6501660d8074c8e8493aba5",
    "libbase.so": "70f3f1b58a36aba2420882c8b86a58be4b90c50f2e0829ca7c44a998967d76bf",
    "libcutils.so": "0031d87c283735ac3ab2241f5d214d6c460ac9881a02660588b6b912d5537295",
    "libutils.so": "8a214952c74211d24913257f9f30dac04609d0a42c047c0f2970975a7d54df56",
    "libc++.so": "c11b1dde676a67cfbc27c8f3c47a5132959e477a12b96f23bb1fb09d66f40dd9",
}
DONOR_LIBS = {
    "libhidltransport.so": "77b2237332185382961593a302cb9fe7fc396ab27e7c79de894388a6f17f1862",
    "liblog.so": "9c79abbe94c7ed4813d9b159cf33bd0a542285fdbd8c6af2baf21d74f83202f3",
    "libfmq.so": "bcc5b746a3dab7c7acb049143e2f5d20a8fb4e326d0a4da2d75e259429a9570c",
    "libbinder_ndk.so": "2b3e5ea752315832575fe50ca4293c22fc866c08b516821888a58351522dc2e7",
}

def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def mkdir_output() -> None:
    """Keep scratch and results under this checkout, not junctions or symlinks."""
    for part in (REPO, REPO / "out", REPO / "out/system_ext", OUT):
        if part.exists():
            attrs = getattr(part.lstat(), "st_file_attributes", 0)
            if not part.is_dir() or part.is_symlink() or attrs & 0x400:
                raise ValueError(f"Unsafe output directory: {part}")
        else:
            part.mkdir()

def stage_headers(archive_path: Path, work: Path) -> None:
    """Extract pinned regular header entries without materializing archive links."""
    if digest(archive_path.read_bytes()) != EXPECTED_HEADERS:
        raise ValueError("Unexpected platform header archive")
    prefixes = tuple(name + "/" for name in PLATFORM_DIRS)
    with tarfile.open(archive_path, "r:gz") as archive:
        seen = set()
        for member in archive.getmembers():
            if not member.isfile() or not member.name.startswith(prefixes):
                continue
            rel = PurePosixPath(member.name)
            if rel.is_absolute() or ".." in rel.parts or "\\" in member.name or ":" in member.name:
                raise ValueError(f"Unsafe header archive member: {member.name}")
            if member.name.casefold() in seen:
                raise ValueError(f"Duplicate header path: {member.name}")
            seen.add(member.name.casefold())
            target = work.joinpath(*rel.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            entry = archive.extractfile(member)
            if entry is None:
                raise RuntimeError(f"Missing archive data: {member.name}")
            with entry, target.open("xb") as output:
                shutil.copyfileobj(entry, output)

def stage_libs(volume, file_type, prefix: str, expected: dict[str, str], work: Path) -> None:
    """Copy only fixed link-time dependencies from an already provided image."""
    for name, checksum in expected.items():
        file = volume.inode_at(prefix + name)
        if not isinstance(file, file_type):
            raise ValueError(f"Missing regular file: {prefix}{name}")
        with file.open("rb") as stream:
            data = stream.read()
        if digest(data) != checksum:
            raise ValueError(f"Link ABI digest mismatch: {name}")
        (work / name).write_bytes(data)

def file_digest(path: Path) -> str:
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()

def main() -> None:
    global OUT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ndk", type=Path, default=REPO / "toolchain/local/controller-r27d")
    parser.add_argument("--headers", type=Path, default=REPO / "inputs/dependencies/toolchains/aosp_vndk31_headers_2df3781.tar.gz")
    parser.add_argument("--quest-system", type=Path, default=REPO / "inputs/quest_pro_v74/partitions/quest_system.img")
    parser.add_argument("--vndk-apex", type=Path, default=REPO / "inputs/dependencies/android_12l_gsi/gsi_vndk_v30.apex")
    parser.add_argument("--ext4-python", type=Path, default=REPO / "toolchain/local/python-ext4")
    parser.add_argument("--match-target", action="store_true", help="require historical SHA-256 and keep its diagnostic path text")
    parser.add_argument("--local-deps", action="store_true", help="verify and use only project inputs and toolchain")
    parser.add_argument(
        "--run-name",
        help="write to out/system_ext/controller-<run-name>; the name must be unused and simple",
    )
    args = parser.parse_args()
    if args.run_name:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", args.run_name):
            parser.error("--run-name must use lowercase letters, digits and hyphens")
        OUT = OUT.parent / ("controller-" + args.run_name)
    if args.local_deps:
        if not args.match_target:
            parser.error("--local-deps requires --match-target")
        with (HERE / "controller-local-toolchain-lock.json").open(encoding="utf-8") as f:
            support = json.load(f)
        args.ndk = REPO / support["ndk"]["root"]
        args.headers = REPO / support["headers"]["file"]
        args.ext4_python = REPO / support["reader"]["root"]
        args.quest_system = REPO / "inputs/quest_pro_v74/partitions/quest_system.img"
        vndk_dir = REPO / support["vndk"]["root"]
        for row in support["ndk"]["files"]:
            tool = args.ndk / row["path"]
            if tool.stat().st_size != row["bytes"] or file_digest(tool) != row["sha256"]:
                raise ValueError(f"Locked local tool file mismatch: {tool}")
        if file_digest(args.quest_system) != "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf":
            raise ValueError("Locked project Quest stock system image mismatch")
    if args.match_target and not args.run_name:
        OUT = OUT.with_name("controller-local-exact" if args.local_deps else "controller-exact")

    ndk = args.ndk.resolve(strict=True)
    version = (ndk / "source.properties").read_text(encoding="utf-8")
    if "Pkg.Revision = " + EXPECTED_NDK not in version.splitlines():
        raise ValueError("Unexpected NDK version")
    bins = ndk / "toolchains/llvm/prebuilt/windows-x86_64/bin"
    clang = bins / "clang++.exe"
    readelf = bins / "llvm-readelf.exe"
    with (HERE / "controller-source-lock.json").open(encoding="utf-8") as stream:
        lock = json.load(stream)
    source_dir = HERE / "controller"
    for rel, checksum in lock["sha256"].items():
        if digest((source_dir / rel).read_bytes()) != checksum:
            raise ValueError(f"Staged source digest mismatch: {rel}")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(args.ext4_python.resolve(strict=True)))
    from ext4 import Volume, File
    mkdir_output()
    target = OUT / "vrx-controller-scaffold"
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(prefix="compile-", dir=OUT) as temp:
        work = Path(temp)
        stage_headers(args.headers, work)
        with args.quest_system.open("rb") as stream:
            stage_libs(Volume(stream), File, "/system/lib64/", DONOR_LIBS, work)
        if args.local_deps:
            for name, expected in VNDK_LIBS.items():
                data = (vndk_dir / name).read_bytes()
                if digest(data) != expected:
                    raise ValueError(f"Locked project VNDK library mismatch: {name}")
                (work / name).write_bytes(data)
        else:
            with ZipFile(args.vndk_apex) as apex:
                payload = apex.read("apex_payload.img")
            stage_libs(Volume(io.BufferedReader(io.BytesIO(payload))), File, "/lib64/", VNDK_LIBS, work)
        diagnostic_prefix = HISTORICAL_TEXT_PREFIX if args.match_target else "/vrx-build"
        flags = [
            "--target=aarch64-linux-android32", "-std=c++20", "-O2",
            "-Wall", "-Wextra", "-Werror", "-fno-rtti", "-nostdinc++", "-nostdlib++",
            "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
            f"-fmacro-prefix-map={work}={diagnostic_prefix}",
            f"-fmacro-prefix-map={source_dir}=/vrx-source",
        ]
        for rel in lock["includes"]:
            flags.extend(("-I", str(source_dir / rel)))
        for rel in PLATFORM_DIRS:
            flags.extend(("-isystem", str(work / rel)))
        sources = [str(source_dir / rel) for rel in lock["entries"]]
        libraries = [
            "-lfmq", "-lhidltransport", "-lhidlbase", "-lbase", "-lcutils",
            "-lutils", "-l:libc++.so", "-llog", "-ldl", "-lbinder_ndk",
            "-Wl,--strip-all", "-Wl,--no-undefined",
        ]
        built = work / target.name
        env = {**os.environ, "TMP": str(work), "TEMP": str(work)}
        subprocess.run([str(clang), *flags, "-L.", *sources, *libraries, "-o", str(built)],
                       cwd=work, env=env, check=True)
        elf = subprocess.check_output([str(readelf), "-h", "-d", str(built)], text=True, encoding="utf-8")
        if "ELF64" not in elf or "AArch64" not in elf:
            raise ValueError("Unexpected controller target architecture")
        data = built.read_bytes()
        if args.match_target and digest(data) != EXPECTED_BIN:
            raise ValueError(f"Historical digest mismatch: {digest(data)}")
        with target.open("xb") as output:
            output.write(data)
        print(elf)
        print(json.dumps({
            "target": str(target), "bytes": len(data), "sha256": digest(data),
            "historical_v365_sha256": EXPECTED_BIN,
            "matches_historical_v365": digest(data) == EXPECTED_BIN,
        }, indent=2))

if __name__ == "__main__":
    main()
