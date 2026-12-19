"""Rebuild the V152 WindowManager display-size services.jar from locked Quest stock.

Only the two reviewed same-length code-item edits in classes2.dex are applied.
No ART/ODEZ files are produced here: those require the target Android 12L ART
compiler and remain an explicit blocker for complete SYSTEM_B.
"""
from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any
from zipfile import ZIP_STORED, ZipFile
import zlib
from struct import pack_into, unpack_from

QUEST_SYSTEM_SHA = "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf"
QUEST_SYSTEM_BYTES = 1178271744
SOURCE_JAR_SHA = "f72c4562284018b4e78d9b9cddf7e5959ae96aabdcdd1a24ea05899e155ada64"
TARGET_JAR_SHA = "ac182810ce727511e7cdeb4614ce72e3c9e60ea80121a883e019a6e4a22e31b5"
TARGET_JAR_BYTES = 16897337
EXT4_PY_SHA = "a416e4d414aaef75214b3c977692275ec0b9351b0a59edcdd90237cfbc52275a"
CRC_EXTENSION_SHA = "15bcc02b5bbab49ec983cef4ccc7d9f42ef1f111935943a8e2b392ed1f8a7e13"
BUILD_TOOLS = {
    "zipalign.exe": "aa2475ce201962b871fb8daec020da03fd6292c9c1f422cd0fe2e39b20d4f673",
    "dexdump.exe": "076f745ff314fa7e78b0ecf06373f4809722d6568570da732bdaed2dd520c66e",
    "libwinpthread-1.dll": "c8544462f6129139a4ccd1739afdaf8e93e73c9602b4a5f2610a30ecbc08f36b",
}

JAR_PATH = "/system/framework/services.jar"
DEX_NAME = "classes2.dex"
QUERY_DISPATCH = 0x3BD206
UNSUPPORTED_DISPATCH = bytes.fromhex("1a07 6b47 6e20 cda6 7000 0f01")
READ_DISPATCH = bytes.fromhex("7020 05a0 0600 0a07 2900 0200")
SIZE_WRITE_PATH = 0x3BD786
WRITE_DISPATCH = bytes.fromhex("1a06 11c0 6e20 88a7 0600 0a06 12f3")
REJECT_WRITE = bytes.fromhex("1a00 6b47 6e20 cda6 0600 12f3 0f03")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ext4_fingerprint(directory: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*.py")):
        if "__pycache__" not in path.parts:
            digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def verify_pins(quest_system: Path, build_tools: Path, ext4_module: Path) -> None:
    require(quest_system.is_file(), f"Missing input: {quest_system}")
    require(quest_system.stat().st_size == QUEST_SYSTEM_BYTES, "Unexpected Quest system length")
    require(sha256(quest_system) == QUEST_SYSTEM_SHA, "Quest system SHA256 mismatch")
    for name, expected in BUILD_TOOLS.items():
        require(sha256(build_tools / name) == expected, f"Build-tool SHA256 mismatch: {name}")
    require(ext4_fingerprint(ext4_module) == EXT4_PY_SHA, "Python ext4 reader fingerprint mismatch")
    require(
        sha256(ext4_module / "crcmod/_crcfunext.cp310-win_amd64.pyd") == CRC_EXTENSION_SHA,
        "CRC extension fingerprint mismatch",
    )


def verified_output(directory: Path) -> Path:
    project = Path(__file__).resolve().parents[3]
    allowed = project / "out" / "system_services_jar"
    candidate = directory.absolute()
    require(candidate != allowed and allowed in candidate.parents,
            "Output must be a fresh child of out/system_services_jar")
    for item in [candidate, *candidate.parents]:
        if item == project.parent:
            break
        if item.exists():
            require(not item.is_symlink(), f"Symlink output component is forbidden: {item}")
            attributes = getattr(item.stat(), "st_file_attributes", 0)
            require(not (attributes & 0x400), f"Reparse-point output component is forbidden: {item}")
    require(not candidate.exists(), f"Refusing to overwrite an existing output: {candidate}")
    require(allowed.resolve() in candidate.resolve().parents, "Resolved output escaped out/system_services_jar")
    return candidate


def adapt_dex(original: bytes) -> bytes:
    """Apply exact same-length edits and recompute DEX header SHA-1/Adler-32."""
    require(original.startswith(b"dex\n039\0"), "Expected Quest v74 DEX 039")
    require(len(original) >= SIZE_WRITE_PATH + len(WRITE_DISPATCH), "Truncated services classes2.dex")
    updated = bytearray(original)
    for offset, expected, replacement in (
        (QUERY_DISPATCH, UNSUPPORTED_DISPATCH, READ_DISPATCH),
        (SIZE_WRITE_PATH, WRITE_DISPATCH, REJECT_WRITE),
    ):
        end = offset + len(expected)
        require(original[offset:end] == expected, f"Unexpected code at DEX offset {offset:#x}")
        require(len(replacement) == len(expected), "DEX replacement length changed")
        updated[offset:end] = replacement
    updated[12:32] = hashlib.sha1(updated[32:]).digest()
    pack_into("<I", updated, 8, zlib.adler32(updated[12:]))
    return bytes(updated)


def run_tool(arguments: list[str], logfile: Path, cwd: Path) -> int:
    result = subprocess.run(
        arguments,
        cwd=cwd,
        capture_output=True,
        timeout=120,
        check=False,
        env={**os.environ, "TZ": "UTC"},
    )
    logfile.write_bytes(result.stdout + result.stderr)
    return result.returncode


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("quest-system", "build-tools", "ext4-module", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    return parser.parse_args(argv)


def main() -> int:
    args = parse_arguments()
    quest_system = args.quest_system.resolve()
    build_tools = args.build_tools.resolve()
    ext4_module = args.ext4_module.resolve()
    output = verified_output(args.output)
    verify_pins(quest_system, build_tools, ext4_module)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ext4_module))
    from ext4 import Volume

    report: dict[str, Any] = {
        "status": "running",
        "scope": "V152 services.jar source patch only; ART/ODEZ are not built",
        "deployable": False,
        "device_access": False,
        "input_sha256": QUEST_SYSTEM_SHA,
        "source_jar_sha256": SOURCE_JAR_SHA,
        "target_jar_sha256": TARGET_JAR_SHA,
        "target_jar_bytes": TARGET_JAR_BYTES,
        "modified_dex": DEX_NAME,
        "query_dispatch_offset": hex(QUERY_DISPATCH),
        "blocked_size_write_offset": hex(SIZE_WRITE_PATH),
        "build_tool_sha256": BUILD_TOOLS,
    }
    exit_code = 1
    try:
        with quest_system.open("rb") as stream:
            volume = Volume(stream, offset=0)
            jar = volume.inode_at(JAR_PATH).open().read()
        require(digest_bytes(jar) == SOURCE_JAR_SHA, "Extracted Quest services.jar SHA256 mismatch")
        with ZipFile(BytesIO(jar)) as source:
            require(DEX_NAME in source.namelist(), "Quest services.jar lacks classes2.dex")
            adapted_bytes = adapt_dex(source.read(DEX_NAME))

        output.mkdir(parents=True)
        unaligned = output / "unaligned.jar"
        aligned = output / "aligned.jar"
        final_jar = output / "services.jar"
        (output / "classes2.dex").write_bytes(adapted_bytes)
        with ZipFile(BytesIO(jar)) as source, ZipFile(unaligned, "w") as target:
            target.comment = source.comment
            for entry in source.infolist():
                contents = source.read(entry)
                if entry.filename == DEX_NAME:
                    contents = adapted_bytes
                target.writestr(entry, contents)

        rc = run_tool(
            [str(build_tools / "dexdump.exe"), "-c", "classes2.dex"],
            output / "dexdump.log",
            cwd=output,
        )
        require(rc == 0, f"dexdump failed: {rc}")
        rc = run_tool(
            [str(build_tools / "zipalign.exe"), "4", unaligned.name, aligned.name],
            output / "zipalign.log",
            cwd=output,
        )
        require(rc == 0, f"zipalign failed: {rc}")
        rc = run_tool(
            [str(build_tools / "zipalign.exe"), "-c", "4", aligned.name],
            output / "zipalign-check.log",
            cwd=output,
        )
        require(rc == 0, f"zipalign verification failed: {rc}")
        result = aligned.read_bytes()
        require(digest_bytes(result) == TARGET_JAR_SHA, "Services JAR identity differs from V152")
        with ZipFile(BytesIO(jar)) as source, ZipFile(BytesIO(result)) as target:
            require(source.namelist() == target.namelist(), "Archive member list changed")
            for entry in target.infolist():
                if entry.filename.endswith(".dex"):
                    name_size, extra_size = unpack_from("<HH", result, entry.header_offset + 26)
                    data_offset = entry.header_offset + 30 + name_size + extra_size
                    require(entry.compress_type == ZIP_STORED and data_offset % 4 == 0,
                            f"Misaligned or compressed DEX: {entry.filename}")
                expected = source.read(entry.filename)
                if entry.filename == DEX_NAME:
                    expected = adapted_bytes
                require(target.read(entry.filename) == expected,
                        f"Unexpected archive content change: {entry.filename}")
        shutil.copyfile(aligned, final_jar)
        report.update({
            "status": "exact_v152_services_jar_rebuilt",
            "candidate_sha256": digest_bytes(result),
            "candidate_bytes": len(result),
            "e2fsck_exit": None,
            "remaining_gap": (
                "services.jar rule is closed. V152 still requires six target-ART-compiled "
                "art/odex/vdex products before the V161 system assembly can run."
            ),
        })
        exit_code = 0
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        report["originals_unchanged"] = (
            sha256(quest_system) == QUEST_SYSTEM_SHA
            and all(sha256(build_tools / name) == expected for name, expected in BUILD_TOOLS.items())
        )
        if not report["originals_unchanged"]:
            report["status"] = "input_integrity_failure"
            exit_code = 1
        (output / "result.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
