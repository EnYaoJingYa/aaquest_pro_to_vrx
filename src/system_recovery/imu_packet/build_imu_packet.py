"""Compile and exercise an isolated historical VRX IMU packet serializer."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
from struct import pack, unpack, unpack_from
import subprocess
import tarfile
import tempfile

RECIPE = Path(__file__).resolve().parent
PROJECT = RECIPE.parents[2]
NDK_ROOT = "toolchain/local/controller-r27d"
TOOL_DIR = "toolchains/llvm/prebuilt/windows-x86_64/bin"
TOOLCHAIN_LOCK = "11edae622d7458cf3f468136d382f9606bd50be28737307e8ffabc314aefa16c"
HEADERS_SHA = "0e8fd006ebc7ef474954a16554e04070dd8159c5ed50f4a8d3b2f78e8239e8ab"
HEADER_PREFIX = "external/libcxx/include/"
SOURCE_NAMES = ("vrx_meta_imu_packet.cpp", "vrx_meta_imu_packet.h", "vrx_sensor_time.h")
ELF_SHA = "8567349cd167d151c0ff292366918cc67718f8020f22a2ce79cc3f30db1d6154"
HOST_SYMBOL = "VrxEncodeMetaHostImuPacket"
MEM_LIMIT = 0x800000
REPARSE = 0x400
RUN_NAME_RE = re.compile(r"imu-packet-[a-z0-9-]{1,32}")


def require(condition: bool, message: str) -> None:
    """Fail closed when an input is incomplete or out of scope."""
    if not condition:
        raise ValueError(message)


def check_regular(path: Path) -> Path:
    """Accept only a regular file confined to the project without junctions."""
    require(path.is_file() and path.resolve(strict=True).is_relative_to(PROJECT),
            f"Project file missing: {path.name}")
    for parent in (path, *path.parents):
        if parent.is_relative_to(PROJECT):
            require(not parent.is_symlink() and not getattr(parent.lstat(), "st_file_attributes", 0) & REPARSE,
                    f"Reparse point rejected: {parent.name}")
    return path


def digest_file(path: Path) -> str:
    """Hash without loading large pinned compiler inputs into memory."""
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checked_file(path: Path, digest: str) -> Path:
    """Return a regular, pinned input or stop the build."""
    require(digest_file(check_regular(path)) == digest, f"Pinned digest mismatch: {path.name}")
    return path


def check_toolchain() -> tuple[Path, int]:
    """Check all files used by the existing locked project-local NDK."""
    lock = checked_file(PROJECT / "src/system_ext/controller-local-toolchain-lock.json", TOOLCHAIN_LOCK)
    ndk = json.loads(lock.read_text(encoding="utf-8"))["ndk"]
    require(ndk["root"] == NDK_ROOT, "Unexpected NDK path")
    root = PROJECT / NDK_ROOT
    expected = {record["path"] for record in ndk["files"]}
    require(len(expected) == len(ndk["files"]), "Duplicate NDK file pin")
    for record in ndk["files"]:
        checked_file(root / record["path"], record["sha256"])
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    require(expected == actual, "Unexpected NDK inventory")
    tools = root / TOOL_DIR
    require(all(f"{TOOL_DIR}/{name}" in expected for name in ("clang++.exe", "ld.lld.exe", "llvm-readelf.exe")),
            "Compiler/linker/audit tool missing from pin")
    return tools, len(expected)


def header_path(name: str) -> PurePosixPath:
    """Return the safe relative path of an allowlisted libc++ header."""
    require(name.startswith(HEADER_PREFIX), "Header outside libc++ include")
    tail = name[len(HEADER_PREFIX):]
    require(all(part not in ("", ".", "..") for part in tail.split("/"))
            and "\\" not in tail and ":" not in tail, "Unsafe header path")
    return PurePosixPath(tail)


def unpack_headers(destination: Path) -> int:
    """Extract only regular files under the reviewed C++ header subtree."""
    path = checked_file(PROJECT / "toolchain/local/controller-aosp-headers-2df3781.tar.gz", HEADERS_SHA)
    destination.mkdir()
    count = 0
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            if not member.name.startswith(HEADER_PREFIX) or member.isdir():
                continue
            relative = header_path(member.name)
            require(member.isfile() and 0 <= member.size <= 8 * 1024 * 1024, "Unsafe header archive member")
            target = destination.joinpath(*relative.parts)
            require(target.resolve().is_relative_to(destination), "Header escaped scratch directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            stream = archive.extractfile(member)
            require(stream is not None, "Missing header stream")
            with stream, target.open("xb") as out:
                shutil.copyfileobj(stream, out)
            count += 1
    require(count == 183 and (destination / "array").is_file(), "Incomplete C++ header set")
    return count


def parse_elf(data: bytes) -> tuple[int, tuple[tuple[int, int, bytes], ...]]:
    """Return executable entry and bounded PT_LOAD ranges from ELF64 AArch64."""
    require(len(data) >= 64 and data[:7] == b"\x7fELF\x02\x01\x01", "Not little-endian ELF64")
    image_type, arch, version = unpack_from("<HHI", data, 16)
    require(image_type == 2 and arch == 183 and version == 1, "Not an AArch64 ET_EXEC")
    entry = unpack_from("<Q", data, 24)[0]
    position = unpack_from("<Q", data, 32)[0]
    step, count = unpack_from("<HH", data, 54)
    require(56 == step and 0 < count <= 32 and 64 <= position
            and position + step * count <= len(data), "Malformed ELF program header table")
    loads = []
    for i in range(count):
        tag, flags, offset, address, _, size, mem_size, _ = unpack_from("<IIQQQQQQ", data, position + i * step)
        if tag != 1:
            continue
        require(0 <= size <= mem_size and address + mem_size <= MEM_LIMIT
                and offset + size <= len(data), "PT_LOAD outside fixture bounds")
        loads.append((address, flags, data[offset:offset + size]))
    require(any(flags & 1 and start <= entry < start + len(payload)
                for start, flags, payload in loads), "ELF entry not in loaded executable bytes")
    return entry, tuple(loads)


def host_address(table: str, loads: tuple[tuple[int, int, bytes], ...]) -> int:
    """Require a unique host entry within executable segments."""
    matches = [line.split() for line in table.splitlines()
               if line.strip().endswith(f" {HOST_SYMBOL}")]
    require(len(matches) == 1 and len(matches[0]) >= 8 and matches[0][3] == "FUNC"
            and matches[0][6] != "UND", "Missing or ambiguous host symbol")
    entry = int(matches[0][1], 16)
    require(any(flags & 1 and start <= entry < start + len(payload)
                for start, flags, payload in loads), "Host entry not in loaded executable bytes")
    return entry


def run_fixture(direct: int, host: int, loads: tuple[tuple[int, int, bytes], ...]) -> int:
    """Run real AArch64 code on synthetic measurements, without hardware."""
    from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc
    from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X30

    vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    vm.mem_map(0, MEM_LIMIT)
    vm.mem_map(0x900000, 0x10000)
    vm.mem_map(0xA00000, 0x1000)
    for start, _, payload in loads:
        if payload:
            vm.mem_write(start, payload)
    sentinel = b"\xA5" * 72

    def call(entry: int, packet: bytes, inptr: int = 0x900000, outptr: int = 0x901000) -> tuple[int, bytes]:
        vm.mem_write(0x900000, packet)
        vm.mem_write(0x901000, sentinel)
        for register, value in [(UC_ARM64_REG_X0, inptr), (UC_ARM64_REG_X1, outptr),
                                (UC_ARM64_REG_X30, 0xA00000), (UC_ARM64_REG_SP, 0x90F000)]:
            vm.reg_write(register, value)
        vm.emu_start(entry, 0xA00000, count=1000)
        require(vm.reg_read(UC_ARM64_REG_PC) == 0xA00000, "ARM64 fixture did not return within its instruction limit")
        status = unpack("<i", pack("<I", vm.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF))[0]
        return status, bytes(vm.mem_read(0x901000, 72))

    values = (700, 800, 900, 31.5, 1.25, -2.5, 3.75, -4.25, 5.5, -6.75)
    direct_bytes = pack("<QQQ7f4x", *values)
    expected = pack("<QQQQQ7f4x", *values[:3], 0, 2**64 - 1, *values[3:])
    require(call(direct, direct_bytes) == (0, expected), "Direct serialization failed")
    host_expected = pack("<QQQQQ7f4x", 800, 800, 900, 0, 2**64 - 1, *values[3:])
    require(call(host, pack("<QQ7f4x", *values[1:])) == (0, host_expected), "Host serialization failed")
    checks = 2
    for index in range(10):
        for bad in ((0,) if index < 3 else (float("nan"), float("inf"), float("-inf"))):
            edited = list(values)
            edited[index] = bad
            require(call(direct, pack("<QQQ7f4x", *edited)) == (-61, sentinel), "Missing or invalid field acceptance")
            checks += 1
    require(call(direct, pack("<QQQ7f4x", 700, 800, 799, *values[3:])) == (-116, sentinel), "Stale direct arrival")
    require(call(host, pack("<QQ7f4x", 800, 799, *values[3:])) == (-116, sentinel), "Stale host arrival")
    require(call(host, pack("<QQ7f4x", 0, 900, *values[3:])) == (-61, sentinel), "Missing host capture")
    checks += 3
    for inptr, outptr in [(0, 0x901000), (0x900000, 0)]:
        require(call(direct, direct_bytes, inptr, outptr) == (-22, sentinel), "Null serializer pointer")
        checks += 1
    return checks


def build_once(cwd: Path, source: Path, headers: Path, tools: Path, env: dict[str, str]) -> Path:
    """Link a new no-runtime serializer executable in its own work directory."""
    cwd.mkdir()
    output = cwd / "imu_packet.elf"
    command = [str(tools / "clang++.exe"), "--target=aarch64-linux-android32", "-std=c++20", "-O2",
               "-Wall", "-Wextra", "-Werror", "-fno-exceptions", "-fno-rtti", "-nostdinc++", "-isystem", str(headers),
               "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H", "-nostdlib", "-static", "-Wl,--no-undefined",
               "-Wl,-e,VrxEncodeMetaImuPacket", "-Wl,-Ttext=0x100000", "-Wl,--build-id=none",
               str(source), "-o", str(output)]
    subprocess.run(command, cwd=cwd, env=env, check=True, timeout=60)
    return output


def output_directory(run_name: str) -> Path:
    """Validate the optional output name and reject redirected output parents."""
    require(RUN_NAME_RE.fullmatch(run_name) is not None, "Expected run name imu-packet-<lowercase suffix>")
    path = PROJECT / "out/system_recovery" / run_name
    require(path.resolve().is_relative_to(PROJECT / "out"), "Output escaped project")
    for folder in (path, *path.parents):
        if folder.is_relative_to(PROJECT) and (folder.exists() or folder.is_symlink()):
            require(folder.is_dir() and not folder.is_symlink()
                    and not getattr(folder.lstat(), "st_file_attributes", 0) & REPARSE,
                    "Output directory is not a regular directory")
    require(not path.exists(), "Output directory must be fresh")
    return path


def build(run_name: str | None = None) -> dict:
    """Compile twice, execute the offline contract, then optionally save the candidate."""
    destination = output_directory(run_name) if run_name is not None else None
    original = json.loads(check_regular(RECIPE / "source-lock.json").read_text(encoding="utf-8"))
    pins = original["files"]
    require(set(pins) == set(SOURCE_NAMES), "Unexpected serializer file inventory")
    for name in SOURCE_NAMES:
        checked_file(RECIPE / name, pins[name])
    tools, tool_count = check_toolchain()
    with tempfile.TemporaryDirectory(prefix="vrx-imu-packet-build-") as temporary:
        stage = Path(temporary).resolve(strict=True)
        headers = stage / "include"
        header_count = unpack_headers(headers)
        windows = Path(os.environ["SystemRoot"])
        env = {"SystemRoot": str(windows), "TEMP": str(stage), "TMP": str(stage),
               "PATH": os.pathsep.join(str(p) for p in (tools, windows / "System32", windows))}
        first = build_once(stage / "clean-a", RECIPE / SOURCE_NAMES[0], headers, tools, env)
        second = build_once(stage / "clean-b", RECIPE / SOURCE_NAMES[0], headers, tools, env)
        elf = first.read_bytes()
        require(elf == second.read_bytes() and sha256(elf).hexdigest() == ELF_SHA, "Independent builds differ from pin")
        direct, loads = parse_elf(elf)
        symbols = subprocess.check_output([str(tools / "llvm-readelf.exe"), "-sW", str(first)], cwd=stage,
                                          env=env, text=True, encoding="utf-8", timeout=30)
        checks = run_fixture(direct, host_address(symbols, loads), loads)
        result = {"status": "serializer_rebuilt_and_synthetic_contract_passed", "source_sha256": pins,
                  "artifact_sha256": ELF_SHA, "artifact_bytes": len(elf), "abi": "AArch64 ELF64",
                  "independent_builds": 2, "identical": True, "synthetic_contract_checks": checks,
                  "ndk_pinned_files": tool_count, "archive_headers": header_count, "readback_build_input": False,
                  "hardware_access": False, "system_ext_built": False, "deployable": False}
        if destination is not None:
            destination.mkdir(parents=True, exist_ok=False)
            with (destination / first.name).open("xb") as output:
                output.write(elf)
            with (destination / "result.json").open("x", encoding="utf-8", newline="\n") as receipt:
                json.dump(result, receipt, sort_keys=True, indent=2)
                receipt.write("\n")
            require(digest_file(check_regular(destination / first.name)) == ELF_SHA, "Saved artifact digest mismatch")
        return result


def main() -> None:
    """Run the scratch-only build by default, or persist one new named artifact."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-name", help="Save at out/system_recovery/imu-packet-<suffix> after passing")
    args = parser.parse_args()
    print(json.dumps(build(args.run_name), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
