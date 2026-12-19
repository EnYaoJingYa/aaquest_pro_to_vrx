"""Build a VRX ROM image which runs v74's native performance calculations."""

import argparse
from collections.abc import Callable
import json
import shutil
import tempfile
from hashlib import sha256 as hash_bytes
from io import BufferedReader, BytesIO
from pathlib import Path
from struct import Struct, pack_into, unpack_from
from typing import NamedTuple
from zipfile import ZipFile

from audit_boot import Volume, file_bytes
from build_boot_probe import install_commands, metadata, run
from build_xr_odm_probe import APEX, _tree
from build_xr_runtime_rom import (
    APK,
    AVB_TOOL,
    AVB_TOOL_SHA256,
    LIBRARY,
    ORIGINAL_LIB_SHA256,
    ROM_LIBRARY,
    SDK,
    sign_apex,
    write_files,
)
from stage_xr_inputs import HERE, sha256
from vrx_subsampled_shader import adapt_subsampled_shader


def verified_odm(path):
    raise RuntimeError("Legacy ODM main path is disabled; use recipes/images/odm_b")

BASE = HERE / "probe_usb_clocks_hal_vrx"
PERFORMANCE_ROM = HERE / "probe_usb_vrx_performance_profile"
NDK = SDK / "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin"
CALL_SITE = 0x69CB88
ORIGINAL_PROFILE = 0x6E5A3C
PROPERTY_GET_PLT = 0x94EAA0
STRCMP_PLT = 0x94E9D0
RX_TEXT = range(0x2E39E0, 0x94E81C, 4)
PAGE = 0x1000
PT_LOAD = 1
PT_PHDR = 6
PF_R = 4
PF_X = 1
PHDR = Struct("<II6Q")


class ProgramHeader(NamedTuple):
    kind: int
    flags: int
    offset: int
    address: int
    physical: int
    size: int
    memory: int
    alignment: int


def aligned(value: int, alignment: int) -> int:
    return (value + alignment - 1) & -alignment


def originals_calling_profile(binary: bytes) -> list[int]:
    """Identify relative B or BL instructions targeting the original profile selector."""
    references = []
    for address in RX_TEXT:
        (word,) = unpack_from("<I", binary, address)
        if word & 0x7C000000 != 0x14000000:
            continue
        distance = word & 0x03FFFFFF
        if distance & (1 << 25):
            distance -= 1 << 26
        if address + distance * 4 == ORIGINAL_PROFILE:
            references.append(address)
    return references


def assemble_profile(output: Path, entry: int) -> bytes:
    """Assemble the board predicate with branches resolved at their final addresses."""
    obj = output / "vrx_performance_profile.o"
    elf = output / "vrx_performance_profile.elf"
    raw = output / "vrx_performance_profile.bin"
    run(NDK / "clang.exe", output, "--target=aarch64-linux-android32", "-c",
        str(HERE / "vrx_performance_profile.S"), "-o", obj.name)
    run(NDK / "ld.lld.exe", output, f"--Ttext={entry:#x}", "--entry=vrx_performance_profile",
        "--no-relax", f"--defsym=quest_performance_profile={ORIGINAL_PROFILE:#x}",
        f"--defsym=quest_property_get={PROPERTY_GET_PLT:#x}",
        f"--defsym=quest_strcmp={STRCMP_PLT:#x}", "-o", elf.name, obj.name)
    run(NDK / "llvm-objcopy.exe", output, "-O", "binary", "--only-section=.text", elf.name, raw.name)
    return raw.read_bytes()


def adapt_performance(binary: bytes, output: Path) -> tuple[bytes, int]:
    """Route one original performance call through a separate read-execute segment."""
    if hash_bytes(binary).hexdigest() != ORIGINAL_LIB_SHA256:
        raise ValueError("Expected the original v74 ARM64 library from the signed APK")
    if originals_calling_profile(binary) != [CALL_SITE] or unpack_from("<I", binary, CALL_SITE)[0] != 0x940123AD:
        raise ValueError("Unexpected call sites for the Quest performance mapper")

    updated, code_address = append_executable(binary, lambda address: assemble_profile(output, address))
    displacement = code_address - CALL_SITE
    if displacement % 4 or not -(1 << 27) <= displacement < (1 << 27):
        raise ValueError("The new call is outside the AArch64 BL range")
    pack_into("<I", updated, CALL_SITE, 0x94000000 | ((displacement // 4) & 0x03FFFFFF))
    return bytes(updated), code_address


def append_executable(binary: bytes, assemble: Callable[[int], bytes]) -> tuple[bytearray, int]:
    """Append one position-independent code page to a verified three-segment v74 ELF."""
    (table_offset,) = unpack_from("<Q", binary, 32)
    entry_size, count = unpack_from("<HH", binary, 54)
    if table_offset != 64 or entry_size != PHDR.size or count != 10:
        raise ValueError("Unexpected v74 program header table")
    headers = [ProgramHeader(*PHDR.unpack_from(binary, table_offset + PHDR.size * i)) for i in range(count)]
    if headers[0].kind != PT_PHDR or headers[0].size != PHDR.size * count:
        raise ValueError("Unexpected PT_PHDR")
    if any(header.kind != PT_LOAD for header in headers[1:4]) or any(
            header.kind == PT_LOAD for header in headers[4:]):
        raise ValueError("Unexpected PT_LOAD arrangement")
    if not headers[1].flags & PF_X or headers[1].address != 0 or headers[1].offset != 0:
        raise ValueError("Unexpected original executable mapping")

    file_offset = aligned(len(binary), PAGE)
    load_address = aligned(max(header.address + header.memory for header in headers[1:4]), PAGE)
    table_size = PHDR.size * (count + 1)
    code_offset = aligned(table_size, 16)
    code_address = load_address + code_offset
    stub = assemble(code_address)
    file_size = code_offset + len(stub)
    if not stub or file_size > PAGE:
        raise ValueError("The added code must fit in its own executable page")

    headers[0] = ProgramHeader(PT_PHDR, PF_R, file_offset, load_address, load_address, table_size, table_size, 8)
    headers.insert(4, ProgramHeader(
        PT_LOAD, PF_R | PF_X, file_offset, load_address, load_address, file_size, file_size, PAGE,
    ))
    updated = bytearray(binary)
    updated.extend(bytes(file_offset - len(updated)))
    updated.extend(b"".join(PHDR.pack(*header) for header in headers))
    updated.extend(bytes(code_offset - table_size))
    updated.extend(stub)
    pack_into("<Q", updated, 32, file_offset)
    pack_into("<H", updated, 56, len(headers))

    return updated, code_address


def main() -> None:
    """Build the ROM on the validated IClocks image and preserve its rollback."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--subsampled-shader", action="store_true",
                        help="Adapt the original GLES subsampled shader")
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(HERE) or output.exists():
        parser.error("Specify a new directory inside the ROM project")

    baseline = PERFORMANCE_ROM if args.subsampled_shader else BASE
    base = verified_odm(baseline)
    base_record = json.loads((baseline / "build.json").read_text(encoding="utf-8"))
    if not base_record["added_files"].get("/bin/hw/vrx-clocks-hal") or sha256(AVB_TOOL) != AVB_TOOL_SHA256:
        raise ValueError("Expected the verified VRX IClocks image and AVB tool")
    with base.open("rb") as stream:
        odm = Volume(stream)
        apex = file_bytes(odm, APEX)
        expected_odm = _tree(odm)
    with ZipFile(BytesIO(apex)) as archive:
        payload_data = archive.read("apex_payload.img")
    payload = Volume(BufferedReader(BytesIO(payload_data)))
    expected_payload = _tree(payload)
    file_system_size = payload.superblock.s_blocks_count_lo * payload.block_size
    apk = file_bytes(payload, APK)
    external_attrs = metadata(payload.inode_at(ROM_LIBRARY))
    apex_attrs = expected_odm[APEX][1]
    with ZipFile(BytesIO(apk)) as driver:
        original_library = driver.read(f"lib/arm64-v8a/{LIBRARY}")

    with tempfile.TemporaryDirectory(prefix="vrx_perf_", dir=output.parent) as stage:
        staging = Path(stage)
        adapted, address = adapt_performance(original_library, staging)
        shader_changes = None
        if args.subsampled_shader:
            if hash_bytes(adapted).hexdigest() != base_record["vrdriver_external_arm64_sha256"]:
                raise ValueError("The baseline native performance adaptation is different")
            adapted, shader_changes = adapt_subsampled_shader(adapted)
        native = staging / LIBRARY
        native.write_bytes(adapted)
        ext4 = staging / "apex_payload.img"
        ext4.write_bytes(payload_data[:file_system_size])
        commands = [f"rm {ROM_LIBRARY}"]
        install_commands(commands, native, ROM_LIBRARY, external_attrs)
        write_files(ext4, commands)
        expected_payload[ROM_LIBRARY] = ("file", external_attrs, sha256(native))
        with ext4.open("rb") as stream:
            if _tree(Volume(stream)) != expected_payload:
                raise ValueError("Unexpected change inside the XR APEX")
        signed = sign_apex(apex, ext4, staging, HERE / "runtime_rom_dev_keys")

        image = staging / "odm.img"
        shutil.copyfile(base, image)
        commands = [f"rm {APEX}"]
        install_commands(commands, signed, APEX, apex_attrs)
        write_files(image, commands)
        expected_odm[APEX] = ("file", apex_attrs, sha256(signed))
        size = base.stat().st_size
        with image.open("rb") as stream:
            if image.stat().st_size != size or _tree(Volume(stream)) != expected_odm:
                raise ValueError("Unexpected change outside the XR APEX")
        manifest = {
            "status": "vrx_native_performance_profile",
            "partition": "odm_b",
            "image": image.name,
            "bytes": size,
            "sha256": sha256(image),
            "previous_image": str(base.relative_to(HERE)),
            "previous_bytes": size,
            "previous_sha256": base_record["sha256"],
            "apex_sha256": sha256(signed),
            "vrdriver_original_apk_sha256": hash_bytes(apk).hexdigest(),
            "vrdriver_external_arm64_sha256": sha256(native),
            "performance_profile_entry": hex(address),
            "performance_profile_call": hex(CALL_SITE),
            "added_files": base_record["added_files"],
        }
        if shader_changes is not None:
            manifest["status"] = "vrx_native_performance_and_subsampled_shader"
            manifest["subsampled_shader"] = shader_changes
        (staging / "build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staging.rename(output)


if __name__ == "__main__":
    main()
