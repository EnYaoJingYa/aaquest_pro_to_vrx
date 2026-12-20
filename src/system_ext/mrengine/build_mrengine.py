"""Rebuild the V365 SYSTEM_EXT_B libmrengine.so patch chain from stock + source.

The proprietary base library is read only from the locked Quest Pro v74
SYSTEM_EXT image.  Every VRX modification is assembled from the checked-in
AArch64 sources and applied in the reviewed chronological order.  No previous
patched library, image, or readback is accepted as an input.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
LOCK = HERE / "source-lock.json"
LIBRARY = "libmrengine.so"

PAGE = 4096
PT_LOAD = 1
PT_PHDR = 6
PROGRAM_HEADER = struct.Struct("<II6Q")

STAGE_HASHES = (
    ("stock", "8a349da7c8fa2a95bc9c0d5b0188c81b5e829ad436cd967956a9fe4150916cae"),
    ("stereo", "822a716cdfa354221febb4b76f714d2a1d035a892ed8612e632819e7b3dde7a0"),
    ("labels4", "eca09af0e46b08e6d2641d7816af2861c87fb6cfc2d450627a6bb97cdc93580f"),
    ("depth", "f373afff253c8d0ceec9c3935b3649fdf5f8b2dd9137e10639f09a553cd844bf"),
    ("color2", "32459eb9d2336c2799a89a94a388476bfaccbaafde3d55f7cde33ac44064f2ea"),
    ("selector6", "0d91e07507295a4a5953aa002999c269f0bfdb92dd85dc7f15a92acbe6cf7fb2"),
    ("labels6", "5c714c0c132265993965295f3c5f6cf13fdbb0babc297c25e1fcf68c15b2d653"),
    ("labels46", "400b1df92c8685ef39e549e4a6c737c472450349a1a28a954f7ed34873e4497e"),
    ("geometry6", "41121b3fa8d2f2d174a986e1e2240802810abc649178fae5f1ab1848f832c112"),
)

STEREO_TARGETS = {
    "get_pair": 0x2CE440,
    "get_ids": 0x5F3E40,
    "rig_ok": 0x566B04,
    "rig_failed": 0x566C54,
    "make_detector": 0x58DAB0,
}
STEREO_SITES = (
    (0x2CE4E8, "01200939E003012AD6FFFF97", True),
    (0x5F3B68, "E8430091E003012AB6000094", True),
    (0x566B00, "52340294E8435039A80A0034", False),
    (0x567498, "E0030F91E103192A86990094", True),
)


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    hasher = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def load_lock() -> dict:
    import json

    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    require(lock.get("schema") == 1, "Unexpected MR source lock")
    for name, row in lock["sources"].items():
        path = HERE / name
        data = path.read_bytes()
        require(
            len(data) == row["bytes"] and digest(data) == row["sha256"],
            f"MR source changed: {name}",
        )
    return lock


def verify_tool(path: Path, expected: str) -> Path:
    require(path.is_file(), f"Missing toolchain binary: {path.name}")
    require(file_digest(path) == expected, f"Toolchain pin differs: {path.name}")
    return path


def va_to_file_offset(binary: bytes, address: int) -> int:
    phoff = struct.unpack_from("<Q", binary, 32)[0]
    entsize, count = struct.unpack_from("<HH", binary, 54)
    for index in range(count):
        kind, _, offset, vaddr, _, filesz, _, _ = struct.unpack_from(
            "<IIQQQQQQ", binary, phoff + index * entsize
        )
        if kind == 1 and vaddr <= address < vaddr + filesz:
            return offset + address - vaddr
    raise ValueError(f"Virtual address 0x{address:x} is outside PT_LOAD")


def decode_branch(site: int, word: int) -> int:
    require(word >> 26 in (0x05, 0x25), f"0x{site:x} is not an AArch64 branch")
    displacement = word & 0x03FFFFFF
    if displacement & (1 << 25):
        displacement -= 1 << 26
    return site + displacement * 4


def branch(site: int, target: int, link: bool = True) -> int:
    delta = target - site
    require(0 < delta < (1 << 27) and delta % 4 == 0, "Branch target out of range")
    return (0x94000000 if link else 0x14000000) | (delta // 4)


def trailing_executable(binary: bytes) -> tuple[int, int, int, int, int, int, int]:
    phoff = struct.unpack_from("<Q", binary, 32)[0]
    entsize, count = struct.unpack_from("<HH", binary, 54)
    matches = []
    for index in range(count):
        slot = phoff + index * entsize
        kind, flags, offset, vaddr, _, filesz, _, alignment = struct.unpack_from(
            "<IIQQQQQQ", binary, slot
        )
        if kind == 1 and flags == 5 and offset + filesz == len(binary):
            matches.append((slot, offset, vaddr, filesz, alignment))
    require(len(matches) == 1, "Expected one trailing executable PT_LOAD")
    slot, offset, vaddr, filesz, alignment = matches[0]
    padding = (-(vaddr + filesz)) & 3
    entry = vaddr + filesz + padding
    return slot, offset, vaddr, filesz, alignment, padding, entry


def append_new_executable_page(binary: bytes, assemble) -> tuple[bytearray, int]:
    phoff = struct.unpack_from("<Q", binary, 32)[0]
    entsize, count = struct.unpack_from("<HH", binary, 54)
    require(phoff == 64 and entsize == PROGRAM_HEADER.size and count == 10,
            "Unexpected original ELF program header table")
    headers = [
        list(PROGRAM_HEADER.unpack_from(binary, phoff + index * PROGRAM_HEADER.size))
        for index in range(count)
    ]
    require(
        headers[0][0] == PT_PHDR and headers[0][5] == PROGRAM_HEADER.size * count,
        "Unexpected PT_PHDR",
    )
    require(
        all(headers[i][0] == PT_LOAD for i in (1, 2, 3))
        and all(headers[i][0] != PT_LOAD for i in range(4, count)),
        "Unexpected original segment arrangement",
    )
    require(
        headers[1][1] & 1 and headers[1][3] == 0 and headers[1][2] == 0,
        "Unexpected original executable mapping",
    )
    align = lambda value, size: (value + size - 1) & -size
    file_offset = align(len(binary), PAGE)
    load_address = align(max(h[3] + h[6] for h in headers[1:4]), PAGE)
    table_size = PROGRAM_HEADER.size * (count + 1)
    code_offset = align(table_size, 16)
    code_address = load_address + code_offset
    stub = assemble(code_address)
    file_size = code_offset + len(stub)
    require(stub and file_size <= PAGE, "Added MR code must fit one RX page")
    headers[0] = [PT_PHDR, 4, file_offset, load_address, load_address,
                  table_size, table_size, 8]
    headers.insert(
        4,
        [PT_LOAD, 5, file_offset, load_address, load_address,
         file_size, file_size, PAGE],
    )
    out = bytearray(binary)
    out.extend(bytes(file_offset - len(out)))
    out.extend(b"".join(PROGRAM_HEADER.pack(*header) for header in headers))
    out.extend(bytes(code_offset - table_size))
    out.extend(stub)
    struct.pack_into("<Q", out, 32, file_offset)
    struct.pack_into("<H", out, 56, len(headers))
    return out, code_address


class Assembler:
    def __init__(self, tools: dict[str, Path], temporary_root: Path):
        self.clang = tools["clang.exe"]
        self.linker = tools["ld.lld.exe"]
        self.objcopy = tools["llvm-objcopy.exe"]
        self.readelf = tools["llvm-readelf.exe"]
        self.temporary_root = temporary_root

    def code(
        self,
        source: Path,
        entry_symbol: str,
        definitions: dict[str, int],
        entry_address: int,
        wanted_symbols: tuple[str, ...] = (),
    ) -> tuple[bytes, dict[str, int]]:
        with tempfile.TemporaryDirectory(prefix="mr-", dir=self.temporary_root) as directory:
            stage = Path(directory)
            obj = stage / "source.o"
            elf = stage / "source.elf"
            binary = stage / "source.bin"
            subprocess.run(
                [
                    str(self.clang),
                    "--target=aarch64-linux-android32",
                    "-I",
                    str(source.parent),
                    "-c",
                    str(source),
                    "-o",
                    str(obj),
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
            subprocess.run(
                [
                    str(self.linker),
                    f"--Ttext={entry_address:#x}",
                    f"--entry={entry_symbol}",
                    "--no-relax",
                    *(f"--defsym={name}={value:#x}" for name, value in definitions.items()),
                    "-o",
                    str(elf),
                    str(obj),
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
            offsets: dict[str, int] = {}
            if wanted_symbols:
                table = subprocess.check_output(
                    [str(self.readelf), "-s", str(elf)],
                    text=True,
                    encoding="utf-8",
                    timeout=60,
                )
                for line in table.splitlines():
                    fields = line.split()
                    if len(fields) >= 8 and fields[6] != "UND" and fields[7] in wanted_symbols:
                        offsets[fields[7]] = int(fields[1], 16) - entry_address
                require(set(offsets) == set(wanted_symbols), "Missing MR link symbol")
            subprocess.run(
                [
                    str(self.objcopy),
                    "-O",
                    "binary",
                    "--only-section=.text",
                    str(elf),
                    str(binary),
                ],
                check=True,
                capture_output=True,
                timeout=60,
            )
            data = binary.read_bytes()
            require(bool(data), "Empty assembled MR source")
            return data, offsets


def extend_trailing(
    binary: bytes,
    code: bytes,
) -> tuple[bytearray, int, int, int, int]:
    slot, _, _, filesz, alignment, padding, entry = trailing_executable(binary)
    new_size = filesz + padding + len(code)
    require(new_size <= alignment, "Appended MR code exceeds RX segment slot")
    out = bytearray(binary)
    out.extend(bytes(padding))
    out.extend(code)
    struct.pack_into("<QQ", out, slot + 32, new_size, new_size)
    return out, entry, slot, padding, new_size


def build_library(stock_library: bytes, assembler: Assembler, *, stop_at_v282: bool = False) -> bytes:
    require(
        len(stock_library) == 7719120
        and digest(stock_library) == STAGE_HASHES[0][1],
        "Quest v74 stock libmrengine.so changed",
    )

    # V269: use the two forward tracking cameras as a safe stereo pair.
    out, entry = append_new_executable_page(
        stock_library,
        lambda address: assembler.code(
            HERE / "vrx_mr_stereo_v269.S", "vrx_mr", STEREO_TARGETS, address
        )[0],
    )
    for index, (site, expected, is_call) in enumerate(STEREO_SITES):
        require(stock_library[site - 8 : site + 4].hex().upper() == expected,
                f"Unexpected V269 site bytes at 0x{site:x}")
        struct.pack_into("<I", out, site, branch(site, entry + index * 4, is_call))
    library = bytes(out)
    require(digest(library) == STAGE_HASHES[1][1], "V269 stereo stage differs")

    # V282: normalize the four numeric online camera labels to cam0..cam3.
    slot, _, _, filesz, alignment, padding, entry = trailing_executable(library)
    code, _ = assembler.code(
        HERE / "vrx_mr_labels_v282.S",
        "vrx_mr_labels",
        {"merge_labels": 0x220D50},
        entry,
    )
    require(filesz + padding + len(code) <= alignment, "V282 code exceeds RX page")
    merge_call = 0x2DE920
    require(library[merge_call - 8 : merge_call + 4].hex().upper() ==
            "69ACEFF2027D099B0C09FD97", "Unexpected V282 merge call site")
    out = bytearray(library + bytes(padding) + code)
    struct.pack_into("<QQ", out, slot + 32, filesz + padding + len(code),
                     filesz + padding + len(code))
    struct.pack_into("<I", out, merge_call, branch(merge_call, entry))
    library = bytes(out)
    require(digest(library) == STAGE_HASHES[2][1], "V282 label stage differs")
    if stop_at_v282:
        return bytes(library)

    # V292: bound stereo depth allocation and validate every writer.
    slot, _, _, filesz, alignment, padding, entry = trailing_executable(library)
    writers = (0x1EBE34, 0x1EC4C0, 0x1ECAE0, 0x1ED1B0)
    empties = (0x1ED010, 0x1ECF38, 0x1ED668, 0x1ED634)
    definitions = {"log_print": 0x717510}
    for index, site in enumerate(writers):
        definitions[f"resume{index}"] = site + 4
        definitions[f"empty{index}"] = empties[index]
    code, _ = assembler.code(HERE / "vrx_mr_depth.S", "entries", definitions, entry)
    require(filesz + padding + len(code) <= alignment, "V292 code exceeds RX page")
    out = bytearray(library + bytes(padding) + code)
    struct.pack_into("<QQ", out, slot + 32, filesz + padding + len(code),
                     filesz + padding + len(code))
    sites = (*writers, 0x350F6C, 0x365F48)
    expected_words = ("808A412D",) * 4 + ("20001FD6", "0000399E")
    for index, site in enumerate(sites):
        require(library[site : site + 4].hex().upper() == expected_words[index],
                f"Unexpected V292 site bytes at 0x{site:x}")
        struct.pack_into("<I", out, site, branch(site, entry + index * 4, False))
    library = bytes(out)
    require(digest(library) == STAGE_HASHES[3][1], "V292 depth stage differs")

    # V346: enable two MR color inputs for Quest device enum 7.
    count_offset = va_to_file_offset(library, 0x65124)
    require(struct.unpack_from("<I", library, count_offset)[0] == 1,
            "V346 color count precondition differs")
    out = bytearray(library)
    struct.pack_into("<I", out, count_offset, 2)
    library = bytes(out)
    require(digest(library) == STAGE_HASHES[4][1], "V346 color-count stage differs")

    # V349: install the six-lens FromFile selector.
    slot, _, _, filesz, alignment, padding, entry = trailing_executable(library)
    definitions = dict(STEREO_TARGETS, update_original=0x2CE4C0)
    code, _ = assembler.code(
        HERE / "vrx_mr_color_v272.S", "vrx_color", definitions, entry
    )
    require(filesz + padding + len(code) <= alignment, "V349 code exceeds RX page")
    update_site = 0x2CE794
    geometry_site = 0x5F3B68
    require(library[update_site - 8 : update_site + 4].hex().upper() ==
            "0101801AE00313AA4BFFFF97", "Unexpected V349 update call site")
    out = bytearray(library + bytes(padding) + code)
    struct.pack_into("<QQ", out, slot + 32, filesz + padding + len(code),
                     filesz + padding + len(code))
    struct.pack_into("<I", out, update_site, branch(update_site, entry))
    struct.pack_into("<I", out, geometry_site, branch(geometry_site, entry + 4))
    library = bytes(out)
    require(digest(library) == STAGE_HASHES[5][1], "V349 selector stage differs")

    # V360: normalize six online camera labels for six-lens FromFile.
    slot, _, _, filesz, alignment, padding, entry = trailing_executable(library)
    code, _ = assembler.code(
        HERE / "vrx_mr_labels_v360.S",
        "vrx_mr_six_labels",
        {"labels_v282_entry": 0x7E7340, "merge_labels": 0x220D50},
        entry,
    )
    require(filesz + padding + len(code) <= alignment, "V360 code exceeds RX page")
    current = decode_branch(
        merge_call, struct.unpack_from("<I", library, va_to_file_offset(library, merge_call))[0]
    )
    require(current == 0x7E7340, "V360 prior label branch changed")
    out = bytearray(library + bytes(padding) + code)
    struct.pack_into("<QQ", out, slot + 32, filesz + padding + len(code),
                     filesz + padding + len(code))
    struct.pack_into(
        "<I", out, va_to_file_offset(library, merge_call), branch(merge_call, entry)
    )
    library = bytes(out)
    require(digest(library) == STAGE_HASHES[6][1], "V360 six-label stage differs")

    # V362: accept the live (online, factory) counts (4,4), (4,6), (6,6).
    slot, _, _, filesz, alignment, padding, entry = trailing_executable(library)
    code, _ = assembler.code(
        HERE / "vrx_mr_labels_v362.S",
        "vrx_mr_labels_v362",
        {"android_log_print": 0x717510, "merge_labels": 0x220D50},
        entry,
    )
    require(filesz + padding + len(code) <= alignment, "V362 code exceeds RX page")
    current = decode_branch(
        merge_call, struct.unpack_from("<I", library, va_to_file_offset(library, merge_call))[0]
    )
    require(current == 0x7E77F4, "V362 prior label branch changed")
    out = bytearray(library + bytes(padding) + code)
    struct.pack_into("<QQ", out, slot + 32, filesz + padding + len(code),
                     filesz + padding + len(code))
    struct.pack_into(
        "<I", out, va_to_file_offset(library, merge_call), branch(merge_call, entry)
    )
    library = bytes(out)
    require(digest(library) == STAGE_HASHES[7][1], "V362 label-bridge stage differs")

    # V363: extend a 4-online/6-factory merge back to all six geometries.
    slot, _, _, filesz, alignment, padding, entry = trailing_executable(library)
    wanted = (
        "vrx_mr_v363_labels",
        "vrx_mr_v363_extend_22",
        "vrx_mr_v363_extend_19",
    )
    code, offsets = assembler.code(
        HERE / "vrx_mr_extend_v363.S",
        "vrx_mr_v363_labels",
        {
            "android_log_print": 0x717510,
            "merge_labels": 0x220D50,
            "build_geometries": 0x2DF8B0,
        },
        entry,
        wanted,
    )
    require(filesz + padding + len(code) <= alignment, "V363 code exceeds RX page")
    out = bytearray(library)
    out.extend(bytes(padding))
    out.extend(code)
    struct.pack_into("<QQ", out, slot + 32, filesz + padding + len(code),
                     filesz + padding + len(code))
    patches = (
        (0x2DE920, entry),
        (0x2CE7F4, entry),
        (0x2DE950, entry + offsets["vrx_mr_v363_extend_22"]),
        (0x2CE85C, entry + offsets["vrx_mr_v363_extend_19"]),
    )
    for site, target in patches:
        struct.pack_into(
            "<I", out, va_to_file_offset(library, site), branch(site, target)
        )
    final = bytes(out)
    require(len(final) == 7724274 and digest(final) == STAGE_HASHES[8][1],
            "V363 final MR library differs from the reviewed target")
    return final


def extract_stock_library(stock_image: Path, lock: dict) -> bytes:
    require(stock_image.is_file(), "Missing locked Quest Pro v74 SYSTEM_EXT image")
    require(file_digest(stock_image) == lock["stock_image_sha256"],
            "Quest stock SYSTEM_EXT image hash changed")
    sys.path.insert(0, str(ROOT / "toolchain/local/python-ext4"))
    from ext4 import Volume

    with stock_image.open("rb") as stream:
        volume = Volume(stream)
        inode = volume.inode_at(lock["stock_member"])
        with inode.open() as member:
            data = member.read()
    require(
        len(data) == lock["stock_member_bytes"]
        and digest(data) == lock["stock_member_sha256"],
        "Quest stock libmrengine.so identity changed",
    )
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stock-system-ext",
        type=Path,
        default=ROOT / "inputs/quest_pro_v74/partitions/quest_system_ext.img",
    )
    parser.add_argument("--sdk-root", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        lock = load_lock()
        output_dir = args.output_dir.resolve()
        if not output_dir.is_relative_to(ROOT / "out"):
            raise ValueError("Generated output must stay under the ignored out/ directory")
        ndk_bin = (
            args.sdk_root.resolve()
            / "ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin"
        )
        tools = {
            name: verify_tool(ndk_bin / name, pin)
            for name, pin in lock["tool_pins"].items()
        }
        stock = extract_stock_library(args.stock_system_ext.resolve(), lock)
        (ROOT / "out").mkdir(exist_ok=True)
        assembler = Assembler(tools, ROOT / "out")
        patched = build_library(stock, assembler)
        output_dir.mkdir(parents=True, exist_ok=True)
        target = output_dir / LIBRARY
        with target.open("xb") as stream:
            stream.write(patched)
        print(f"{target.relative_to(ROOT).as_posix()} {len(patched)} {digest(patched)}")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"ERROR: {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
