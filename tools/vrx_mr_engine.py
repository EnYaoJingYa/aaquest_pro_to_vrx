"""Reproduce the reviewed Quest Pro MR engine adaptations from locked source."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import struct
import subprocess
import tempfile

import stage_android_sdk as ndk
from vrx_ext4 import attrs
from vrx_sources import PRO, ROOT


MRENGINE = "/lib64/libmrengine.so"
SOURCE = ROOT / "src/hardware"
ORIGINAL_SHA = "8a349da7c8fa2a95bc9c0d5b0188c81b5e829ad436cd967956a9fe4150916cae"
V269_SHA = "822a716cdfa354221febb4b76f714d2a1d035a892ed8612e632819e7b3dde7a0"
V282_SHA = "eca09af0e46b08e6d2641d7816af2861c87fb6cfc2d450627a6bb97cdc93580f"
V292_SHA = "f373afff253c8d0ceec9c3935b3649fdf5f8b2dd9137e10639f09a553cd844bf"
V346_SHA = "32459eb9d2336c2799a89a94a388476bfaccbaafde3d55f7cde33ac44064f2ea"
V349_SHA = "0d91e07507295a4a5953aa002999c269f0bfdb92dd85dc7f15a92acbe6cf7fb2"
V360_SHA = "5c714c0c132265993965295f3c5f6cf13fdbb0babc297c25e1fcf68c15b2d653"

COUNT_VA = 0x65124
UPDATE_CALL_SITE = 0x2CE794
GEOMETRY_CALL_SITE = 0x5F3B68
UPDATE_ORIGINAL = 0x2CE4C0
LABEL_CALL_SITE = 0x2DE920
FOUR_LABEL_ENTRY = 0x7E7340
MERGE_ENTRY = 0x220D50

STEREO_SITES = (
    (0x2CE4E8, "01200939e003012ad6ffff97", True),
    (0x5F3B68, "e8430091e003012ab6000094", True),
    (0x566B00, "52340294e8435039a80a0034", False),
    (0x567498, "e0030f91e103192a86990094", True),
)
STEREO_SYMBOLS = {
    "get_pair": 0x2CE440,
    "get_ids": 0x5F3E40,
    "rig_ok": 0x566B04,
    "rig_failed": 0x566C54,
    "make_detector": 0x58DAB0,
}
DEPTH_WRITERS = (0x1EBE34, 0x1EC4C0, 0x1ECAE0, 0x1ED1B0)
DEPTH_EMPTY = (0x1ED010, 0x1ECF38, 0x1ED668, 0x1ED634)
DEPTH_LOG = 0x717510


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def va_to_file_offset(elf: bytes, address: int) -> int:
    _require(elf[:6] == b"\x7fELF\x02\x01", "Expected little-endian ELF64")
    phoff = struct.unpack_from("<Q", elf, 32)[0]
    phentsize, phnum = struct.unpack_from("<HH", elf, 54)
    for index in range(phnum):
        kind, _, offset, vaddr, _, filesz, _, _ = struct.unpack_from(
            "<IIQQQQQQ", elf, phoff + index * phentsize
        )
        if kind == 1 and vaddr <= address < vaddr + filesz:
            return offset + address - vaddr
    raise ValueError(f"VA 0x{address:x} is not file-backed")


def _decode_branch(site: int, word: int) -> int:
    _require(word >> 26 in (0x05, 0x25), f"0x{site:x} is not an AArch64 branch")
    displacement = word & 0x03FFFFFF
    if displacement & (1 << 25):
        displacement -= 1 << 26
    return site + displacement * 4


def _branch(site: int, target: int, *, link: bool) -> int:
    delta = target - site
    _require(0 < delta < 1 << 27 and delta % 4 == 0, f"Branch out of range at 0x{site:x}")
    return (0x94000000 if link else 0x14000000) | (delta >> 2)


def _trailing_rx(elf: bytes):
    phoff = struct.unpack_from("<Q", elf, 32)[0]
    phentsize, phnum = struct.unpack_from("<HH", elf, 54)
    slots = []
    for index in range(phnum):
        slot = phoff + index * phentsize
        segment = struct.unpack_from("<IIQQQQQQ", elf, slot)
        kind, flags, offset, _, _, filesz, _, _ = segment
        if kind == 1 and flags == 5 and offset + filesz == len(elf):
            slots.append((slot, segment))
    _require(len(slots) == 1, "Expected one trailing executable PT_LOAD")
    slot, segment = slots[0]
    _, _, _, vaddr, _, filesz, _, alignment = segment
    pad = (-(vaddr + filesz)) & 3
    return slot, segment, pad, vaddr + filesz + pad


def _append(elf: bytes, code: bytes):
    _require(bool(code), "Empty MR adapter")
    slot, segment, pad, entry = _trailing_rx(elf)
    _, _, _, _, _, filesz, _, alignment = segment
    new_size = filesz + pad + len(code)
    _require(new_size <= alignment, "MR adapter exceeds the trailing RX page")
    out = bytearray(elf)
    out.extend(bytes(pad))
    out.extend(code)
    struct.pack_into("<QQ", out, slot + 32, new_size, new_size)
    return out, entry, slot, filesz, pad, alignment


def _append_first_rx(original: bytes, source: str, entry_name: str,
                     symbols: dict[str, int]) -> tuple[bytearray, int]:
    """Add the first RX page beside the relocated v74 program-header table."""
    phoff = struct.unpack_from("<Q", original, 32)[0]
    phentsize, phnum = struct.unpack_from("<HH", original, 54)
    _require((phoff, phentsize, phnum) == (64, 56, 10),
             "Unexpected locked v74 program header table")
    headers = [
        list(struct.unpack_from("<IIQQQQQQ", original, phoff + index * phentsize))
        for index in range(phnum)
    ]
    _require(headers[0][0] == 6 and headers[0][5] == phentsize * phnum,
             "Unexpected locked v74 PT_PHDR")
    _require(all(header[0] == 1 for header in headers[1:4])
             and all(header[0] != 1 for header in headers[4:]),
             "Unexpected locked v74 PT_LOAD arrangement")
    _require(headers[1][1] & 1 and headers[1][3] == 0 and headers[1][2] == 0,
             "Unexpected locked v74 executable mapping")
    page = 4096
    file_offset = (len(original) + page - 1) & -page
    load_address = (max(header[3] + header[6] for header in headers[1:4])
                    + page - 1) & -page
    table_size = phentsize * (phnum + 1)
    code_offset = (table_size + 15) & -16
    code_address = load_address + code_offset
    code = _assemble(source, code_address, entry_name, symbols)
    file_size = code_offset + len(code)
    _require(bool(code) and file_size <= page, "First MR RX page overflow")
    headers[0] = [6, 4, file_offset, load_address, load_address,
                  table_size, table_size, 8]
    headers.insert(4, [1, 5, file_offset, load_address, load_address,
                       file_size, file_size, page])
    updated = bytearray(original)
    updated.extend(bytes(file_offset - len(updated)))
    updated.extend(b"".join(struct.pack("<IIQQQQQQ", *header) for header in headers))
    updated.extend(bytes(code_offset - table_size))
    updated.extend(code)
    struct.pack_into("<Q", updated, 32, file_offset)
    struct.pack_into("<H", updated, 56, len(headers))
    return updated, code_address


def _assemble(source: str, entry: int, entry_name: str, symbols: dict[str, int]) -> bytes:
    tools = ndk.SDK / ndk.LLVM / "bin"
    with tempfile.TemporaryDirectory(prefix=".vrx-mr-", dir=ROOT / "out") as temporary:
        work = Path(temporary)
        environment = dict(os.environ, TMP=str(work), TEMP=str(work))

        def run(*arguments: object) -> None:
            subprocess.run(
                [str(argument) for argument in arguments],
                cwd=work,
                env=environment,
                timeout=120,
                check=True,
            )

        run(tools / "clang.exe", "--target=aarch64-linux-android32", "-c",
            SOURCE / source, "-o", "adapter.o")
        run(tools / "ld.lld.exe", f"--Ttext={entry:#x}", f"--entry={entry_name}",
            "--no-relax", *(f"--defsym={name}={value:#x}" for name, value in symbols.items()),
            "-o", "adapter.elf", "adapter.o")
        run(tools / "llvm-objcopy.exe", "-O", "binary", "--only-section=.text",
            "adapter.elf", "adapter.bin")
        return (work / "adapter.bin").read_bytes()


def stereo(original: bytes) -> tuple[bytes, dict]:
    _require(digest(original) == ORIGINAL_SHA, "Unexpected locked Quest Pro libmrengine")
    out, entry = _append_first_rx(
        original, "vrx_mr_stereo_v269.S", "vrx_mr", STEREO_SYMBOLS
    )
    for index, (site, expected, link) in enumerate(STEREO_SITES):
        offset = va_to_file_offset(original, site - 8)
        _require(original[offset:offset + 12].hex() == expected, f"Unexpected V269 site 0x{site:x}")
        struct.pack_into("<I", out, va_to_file_offset(original, site),
                         _branch(site, entry + index * 4, link=link))
    result = bytes(out)
    _require(digest(result) == V269_SHA, "V269 stereo adaptation mismatch")
    return result, {
        "name": "four-lens stereo geometry",
        "entry": f"0x{entry:x}",
        "bytes_added": len(out) - len(original),
        "sha256": V269_SHA,
    }


def labels(original: bytes) -> tuple[bytes, dict]:
    _require(digest(original) == V269_SHA, "V269 stereo baseline required")
    slot, segment, pad, entry = _trailing_rx(original)
    _require(segment == (1, 5, 7720960, 8286208, 8286208, 832, 832, 4096),
             "Unexpected V269 trailing RX segment")
    offset = va_to_file_offset(original, LABEL_CALL_SITE - 8)
    _require(original[offset:offset + 12].hex() == "69aceff2027d099b0c09fd97",
             "Unexpected MR calibration merge call")
    code = _assemble("vrx_mr_labels_v282.S", entry, "vrx_mr_labels", {"merge_labels": MERGE_ENTRY})
    _require(pad == 0, "Unexpected V282 instruction padding")
    out, actual_entry, _, _, _, _ = _append(original, code)
    _require(actual_entry == entry and 0 < entry - LABEL_CALL_SITE < 1 << 27,
             "Unexpected V282 label entry")
    struct.pack_into("<I", out, va_to_file_offset(original, LABEL_CALL_SITE),
                     _branch(LABEL_CALL_SITE, entry, link=True))
    result = bytes(out)
    _require(digest(result) == V282_SHA, "V282 four-label adaptation mismatch")
    return result, {
        "name": "four-lens online calibration labels",
        "entry": f"0x{entry:x}",
        "bytes_added": len(code),
        "sha256": V282_SHA,
    }


def depth(original: bytes) -> tuple[bytes, dict]:
    _require(digest(original) == V282_SHA, "V282 label baseline required")
    _, segment, pad, entry = _trailing_rx(original)
    _require(segment == (1, 5, 7720960, 8286208, 8286208, 988, 988, 4096),
             "Unexpected V282 trailing RX segment")
    symbols = {"log_print": DEPTH_LOG}
    for index, site in enumerate(DEPTH_WRITERS):
        symbols[f"resume{index}"] = site + 4
        symbols[f"empty{index}"] = DEPTH_EMPTY[index]
    code = _assemble("vrx_mr_depth.S", entry, "entries", symbols)
    _require(pad == 0, "Unexpected V292 instruction padding")
    out, actual_entry, _, _, _, _ = _append(original, code)
    _require(actual_entry == entry, "Unexpected V292 depth entry")
    sites = (*DEPTH_WRITERS, 0x350F6C, 0x365F48)
    expected = ["808a412d"] * 4 + ["20001fd6", "0000399e"]
    for index, (site, word) in enumerate(zip(sites, expected, strict=True)):
        offset = va_to_file_offset(original, site)
        _require(original[offset:offset + 4].hex() == word, f"Unexpected V292 site 0x{site:x}")
        struct.pack_into("<I", out, offset, _branch(site, entry + index * 4, link=False))
    result = bytes(out)
    _require(digest(result) == V292_SHA, "V292 depth adaptation mismatch")
    return result, {
        "name": "stereo depth capacity and writer guards",
        "entry": f"0x{entry:x}",
        "bytes_added": len(code),
        "sha256": V292_SHA,
    }


def color_count(original: bytes) -> tuple[bytes, dict]:
    _require(digest(original) == V292_SHA, "V292 depth baseline required")
    offset = va_to_file_offset(original, COUNT_VA)
    _require(struct.unpack_from("<I", original, offset)[0] == 1,
             "Unexpected device-7 color stream count")
    out = bytearray(original)
    struct.pack_into("<I", out, offset, 2)
    result = bytes(out)
    _require(digest(result) == V346_SHA, "V346 two-color adaptation mismatch")
    return result, {
        "name": "two color inputs for device 7",
        "virtual_address": f"0x{COUNT_VA:x}",
        "before": 1,
        "after": 2,
        "sha256": V346_SHA,
    }


def selector(original: bytes) -> tuple[bytes, dict]:
    _require(digest(original) == V346_SHA, "V346 two-color baseline required")
    count_offset = va_to_file_offset(original, COUNT_VA)
    _require(struct.unpack_from("<I", original, count_offset)[0] == 2,
             "V346 color stream count changed")
    update_word = struct.unpack_from("<I", original, va_to_file_offset(original, UPDATE_CALL_SITE))[0]
    _require(_decode_branch(UPDATE_CALL_SITE, update_word) == UPDATE_ORIGINAL,
             "Unexpected original MR update target")
    geometry_word = struct.unpack_from(
        "<I", original, va_to_file_offset(original, GEOMETRY_CALL_SITE)
    )[0]
    geometry_target = _decode_branch(GEOMETRY_CALL_SITE, geometry_word)
    _, segment, _, entry = _trailing_rx(original)
    _, _, _, vaddr, _, filesz, _, _ = segment
    _require(vaddr <= geometry_target < vaddr + filesz, "Unexpected V269 geometry target")
    symbols = {
        **STEREO_SYMBOLS,
        "update_original": UPDATE_ORIGINAL,
    }
    code = _assemble("vrx_mr_color_v272.S", entry, "vrx_color", symbols)
    out, actual_entry, _, _, _, _ = _append(original, code)
    _require(actual_entry == entry, "Unexpected six-lens selector entry")
    for site, target in ((UPDATE_CALL_SITE, entry), (GEOMETRY_CALL_SITE, entry + 4)):
        struct.pack_into("<I", out, va_to_file_offset(original, site),
                         _branch(site, target, link=True))
    _require(struct.unpack_from("<I", out, count_offset)[0] == 2,
             "Six-lens selector changed the color count")
    result = bytes(out)
    _require(digest(result) == V349_SHA, "V349 six-lens selector mismatch")
    return result, {
        "name": "FromFile four/six-lens gray and color selector",
        "entry": f"0x{entry:x}",
        "bytes_added": len(code),
        "replaced_geometry_target": f"0x{geometry_target:x}",
        "sha256": V349_SHA,
    }


def six_labels(original: bytes) -> tuple[bytes, dict]:
    _require(digest(original) == V349_SHA, "V349 six-lens baseline required")
    _, _, pad, entry = _trailing_rx(original)
    word = struct.unpack_from("<I", original, va_to_file_offset(original, LABEL_CALL_SITE))[0]
    target = _decode_branch(LABEL_CALL_SITE, word)
    _require(target == FOUR_LABEL_ENTRY, f"Unexpected four-label target 0x{target:x}")
    four_offset = va_to_file_offset(original, FOUR_LABEL_ENTRY)
    _require(original[four_offset:four_offset + 8].hex() == "1f1000f1a1040054",
             "V282 four-label translator prefix changed")
    code = _assemble(
        "vrx_mr_labels_v360.S",
        entry,
        "vrx_mr_six_labels",
        {"labels_v282_entry": FOUR_LABEL_ENTRY, "merge_labels": MERGE_ENTRY},
    )
    out, actual_entry, _, _, _, _ = _append(original, code)
    _require(actual_entry == entry and pad >= 0, "Unexpected six-label entry")
    struct.pack_into("<I", out, va_to_file_offset(original, LABEL_CALL_SITE),
                     _branch(LABEL_CALL_SITE, entry, link=True))
    result = bytes(out)
    _require(digest(result) == V360_SHA, "V360 six-label adaptation mismatch")
    return result, {
        "name": "six-lens online calibration label bridge",
        "entry": f"0x{entry:x}",
        "bytes_added": len(code),
        "sha256": V360_SHA,
    }


def adapt(original: bytes, *, include_six_labels: bool = False) -> tuple[bytes, dict]:
    """Apply the complete reviewed chain to the locked raw Quest Pro library."""
    ndk.verify_local()
    stages = []
    data, detail = stereo(original)
    stages.append(detail)
    for step in (labels, depth, color_count, selector):
        data, detail = step(data)
        stages.append(detail)
    final_stage = "V349"
    if include_six_labels:
        data, detail = six_labels(data)
        stages.append(detail)
        final_stage = "V360"
    return data, {
        "source": "locked_quest_pro_v74_binary_adaptation",
        "original_sha256": ORIGINAL_SHA,
        "final_stage": final_stage,
        "patched_sha256": digest(data),
        "stages": stages,
        "scope": (
            "Keep the VRX FromFile calibration and original validations while "
            "adapting the two-gray/four-gray and zero/two-color MR geometry "
            "selection to the measured six-lens VRX rig."
        ),
    }


def install(fs, sources, *, include_six_labels: bool = False) -> dict:
    """Install the source-built adaptation into system_ext and return provenance."""
    original = sources.read(PRO, "system_ext", MRENGINE)
    patched, details = adapt(original, include_six_labels=include_six_labels)
    volume = sources.volume(PRO, "system_ext")
    metadata = attrs(volume.inode_at(MRENGINE))
    fs.replace(MRENGINE, patched, metadata)
    return details


def verify(fs, sources, details: dict) -> None:
    """Verify the installed library is exactly the reproducible adaptation."""
    expected, _ = adapt(
        sources.read(PRO, "system_ext", MRENGINE),
        include_six_labels=details["final_stage"] == "V360",
    )
    _require(fs.read("", "system_ext", MRENGINE) == expected,
             "Installed MR engine differs from its reviewed adaptation")
    _require(digest(expected) == details["patched_sha256"],
             "Installed MR engine digest differs from build report")
