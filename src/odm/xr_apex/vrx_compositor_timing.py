"""Restore Quest v74 per-slice GPU timing and adaptive kickoff for Lenovo VRX."""

from pathlib import Path
from struct import unpack_from

from build_boot_probe import run
from build_vrx_performance_profile import (
    PAGE, PF_R, PF_X, PHDR, PROPERTY_GET_PLT, PT_LOAD, STRCMP_PLT, ProgramHeader, aligned,
)
from build_vrx_quest_mesh import write_branch

WINDOW = 0x47D308
AUTO_REFRESH = 0x47D670
SLICE = 0x4BC168
ACK = 0x4BC340
VSYNC = 0x4C73A0
VSYNC_DONE = 0x4C7470
SOURCE = Path(__file__).with_suffix(".S")


def assemble(ndk: Path, work: Path, address: int, panel) -> bytes:
    """Link timing selectors and the panel fallback into the existing VRX code page."""
    (work / "panel.h").write_text(panel.header(), encoding="ascii")
    run(ndk / "clang.exe", work, "--target=aarch64-linux-android32", "-c",
        "-include", "panel.h", str(SOURCE), "-o", "timing.o")
    run(ndk / "ld.lld.exe", work, f"--Ttext={address:#x}", "--entry=vrx_slice_index",
        "--no-relax", f"--defsym=quest_property_get={PROPERTY_GET_PLT:#x}",
        f"--defsym=quest_window_resume={WINDOW + 4:#x}",
        f"--defsym=quest_refresh_resume={AUTO_REFRESH + 4:#x}",
        "--defsym=quest_current_surface=0x94f980", "--defsym=quest_dlsym=0x94eb30",
        "--defsym=quest_egl_error=0x94eec0",
        f"--defsym=quest_strcmp={STRCMP_PLT:#x}",
        f"--defsym=quest_slice_resume={SLICE + 4:#x}", f"--defsym=quest_ack_resume={ACK + 4:#x}",
        f"--defsym=quest_vsync_resume={VSYNC + 4:#x}", f"--defsym=quest_vsync_done={VSYNC_DONE:#x}",
        "--defsym=quest_refresh=0x6f3c50", "--defsym=quest_monotonic_ns=0x6f336c",
        "--defsym=quest_disable_ack=0x9b2ae0", "--defsym=quest_ack_default=0x9b2b8a",
        "--defsym=quest_get_bool=0x46a4ec", "--defsym=quest_log=0x3505e8",
        "-o", "timing.elf", "timing.o")
    run(ndk / "llvm-objcopy.exe", work, "-O", "binary", "--only-section=.text",
        "timing.elf", "timing.bin")
    return (work / "timing.bin").read_bytes()


def adapt(server: bytes, ndk: Path, work: Path, panel) -> bytes:
    """Preserve the timer probes, debug opt-outs and unsupported-driver fallback."""
    table, = unpack_from("<Q", server, 32)
    segment = table + 4 * PHDR.size
    header = ProgramHeader(*PHDR.unpack_from(server, segment))
    if (header.kind != PT_LOAD or header.flags != PF_R | PF_X or header.offset != table
            or header.address % PAGE or header.size != header.memory
            or header.offset + header.size != len(server)):
        raise ValueError("Unexpected VRX runtime executable segment")
    offset = aligned(header.size, 16)
    entry = header.address + offset
    code = assemble(ndk, work, entry, panel)
    size = offset + len(code)
    if len(code) <= 0x40 or size > PAGE:
        raise ValueError("Compositor timing code does not fit the existing VRX page")
    result = bytearray(server)
    write_branch(result, SLICE, 0x510412A8, entry)
    write_branch(result, ACK, 0x51041113, entry + 0x20)
    write_branch(result, VSYNC, 0xF9403F20, entry + 0x40)
    write_branch(result, WINDOW, 0x2A1F03E1, entry + 0x18)
    write_branch(result, AUTO_REFRESH, 0x1A9FA7E1, entry + 0x38)
    result.extend(bytes(offset - header.size))
    result.extend(code)
    PHDR.pack_into(result, segment, *header._replace(size=size, memory=size))
    return bytes(result)
