"""Add optional local logging around the Quest v74 OpenXR frame API."""

from hashlib import sha256
from pathlib import Path
from struct import pack_into, unpack_from

from build_boot_probe import run
from build_vrx_performance_profile import NDK, append_executable
from stage_xr_inputs import HERE


BASELINE_CLIENT_SHA256 = "612ada2d2a8cd58c878199134f597b0daebe5db7ce81ccb8e3b524e83ef9c40b"
WAIT_FRAME = 0x2FF89C
END_FRAME = 0x301248
END_TRACE_OFFSET = 0x100
APERTURE_STATE = 0x3004A8
APERTURE_TRACE_OFFSET = 0x200
STAGE_CAPABILITY_CHECK = 0x393DE8
STAGE_PREVIEW_OFFSET = 0x300
STAGE_PREVIEW_PROPERTY = "debug.vrx.stage_preview"


def assemble_trace(output: Path, entry: int, aperture_state: bool, stage_preview: bool) -> bytes:
    """Link the tracing routines to existing library functions at their final addresses."""
    obj = output / "vrx_frame_trace.o"
    elf = output / "vrx_frame_trace.elf"
    raw = output / "vrx_frame_trace.bin"
    defines = ["-DVRX_TRACE_APERTURE"] if aperture_state else []
    if stage_preview:
        defines.append(f'-DVRX_STAGE_PREVIEW_PROPERTY="{STAGE_PREVIEW_PROPERTY}"')
    run(NDK / "clang.exe", output, "--target=aarch64-linux-android32", *defines, "-c",
        str(HERE / "vrx_frame_trace.S"), "-o", obj.name)
    run(NDK / "ld.lld.exe", output, f"--Ttext={entry:#x}", "--entry=vrx_wait_frame", "--no-relax",
        f"--defsym=quest_wait_resume={WAIT_FRAME + 4:#x}",
        f"--defsym=quest_end_resume={END_FRAME + 4:#x}",
        f"--defsym=quest_aperture_resume={APERTURE_STATE + 4:#x}",
        f"--defsym=quest_stage_check_resume={STAGE_CAPABILITY_CHECK + 4:#x}",
        "--defsym=vrx_android_log=0x6a90e0", "--defsym=vrx_property_get=0x6a9120",
        "-o", elf.name, obj.name)
    run(NDK / "llvm-objcopy.exe", output, "-O", "binary", "--only-section=.text", elf.name, raw.name)
    return raw.read_bytes()


def trace_client(binary: bytes, output: Path, *, aperture_state: bool = False,
                 stage_preview: bool = False) -> bytes:
    """Build frame tracing and an optional, separately gated v74 display experiment."""
    if sha256(binary).hexdigest() != BASELINE_CLIENT_SHA256:
        raise ValueError("Expected the verified v74 Guardian client from the VRX lens build")
    if unpack_from("<I", binary, WAIT_FRAME)[0] != 0xD10783FF or unpack_from("<I", binary, END_FRAME)[0] != 0x6DB923E9:
        raise ValueError("Unexpected Quest frame function entries")
    routes = [(WAIT_FRAME, 0), (END_FRAME, END_TRACE_OFFSET)]
    if aperture_state:
        if unpack_from("<I", binary, APERTURE_STATE)[0] != 0xF94043E8:
            raise ValueError("Unexpected Quest aperture state load")
        routes.append((APERTURE_STATE, APERTURE_TRACE_OFFSET))
    if stage_preview:
        if unpack_from("<2I", binary, STAGE_CAPABILITY_CHECK) != (0x12000000, 0x14000002):
            raise ValueError("Unexpected Quest STAGE capability check")
        routes.append((STAGE_CAPABILITY_CHECK, STAGE_PREVIEW_OFFSET))
    updated, entry = append_executable(binary, lambda address: assemble_trace(output, address, aperture_state,
                                                                               stage_preview))
    for site, offset in routes:
        distance = entry + offset - site
        if distance % 4 or not -(1 << 27) <= distance < (1 << 27):
            raise ValueError("Frame trace is outside the AArch64 branch range")
        pack_into("<I", updated, site, 0x14000000 | ((distance // 4) & 0x03FFFFFF))
    return bytes(updated)
