"""Encode Lenovo's RGB lens samples for Quest v74's native mesh loader."""

import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from math import atan, degrees, isclose, isfinite
from pathlib import Path
from struct import Struct, pack_into, unpack_from
from tempfile import TemporaryDirectory

from audit_boot import (
    EyeTangents,
    LensSamples,
    Volume,
    file_bytes,
    normalize_vrx_lens_grid,
    unproject_vrx_lens_samples,
    vrx_panel_lookup,
    vrx_render_tangents,
)
from build_boot_probe import run
from build_vrx_performance_profile import NDK, PAGE, PF_R, PF_X, PHDR, PT_LOAD, ProgramHeader, aligned
from stage_xr_inputs import HERE


MESH_MAGIC = 0x56347807
HEADER = Struct("<IIQQII4f4I8f")
VERTEX = Struct("<10f")
VERTEX_POSITION_STORE = 0x47E558
DISTORTION_DEFAULT = 0x6660E8
APEX_MESH_PATH = "/etc/vrx_distortion.bin"
APEX_MESH_LOCATION = "/apex/com.meta.xr" + APEX_MESH_PATH
GUARDIAN_RUNTIME_SHA256 = "1e546c8a4fa876fe5745e442d6d2ae314e12e6fd273766afc936e1ee2e0b61e9"
FACE_EYE_DISABLED_RUNTIME_SHA256 = "63972ba620c19ceeebae93d729f0f878da07253b2d65e2745ef70f07691a2a7a"
SERVER_FOV_DEFAULT = (0x668E4C, 0xD0FFD648, 0x3DC02900)
CLIENT_FOV_DEFAULT = (0x4F470C, 0xD0FFDA48, 0x3DC24100)


@dataclass(frozen=True)
class OpticalInit:
    dispatch: int
    dispatch_instruction: int
    native_init: int
    property_get: int
    log_print: int
    log_assert: int


SERVER_OPTICAL_INIT = OpticalInit(0x668D94, 0xF0FFD041, 0x668DAC, 0x94EAA0, 0x94E970, 0x94EBF0)
CLIENT_OPTICAL_INIT = OpticalInit(0x4F4654, 0xD0FFDB21, 0x4F466C, 0x6A9120, 0x6A90E0, 0x6A8FA0)


@dataclass(frozen=True)
class MeshDisplay:
    """Display parameters for the mesh's physical viewport and eye textures."""

    device_model: int
    headset_model: int
    panel_pixels: tuple[int, int]
    eye_texture_pixels: tuple[int, int]
    panel_meters: tuple[float, float]
    lens_separation_meters: float
    horizontal_offset_meters: float


def fov_degrees(bounds: EyeTangents) -> tuple[float, float, float, float]:
    """Return the Quest header's up, down, left, right magnitudes."""
    left, right, down, up = bounds
    return degrees(atan(up)), degrees(atan(-down)), degrees(atan(-left)), degrees(atan(right))


def encode_quest_mesh(
    eyes: tuple[LensSamples, LensSamples],
    fovs: tuple[EyeTangents, EyeTangents],
    display: MeshDisplay,
) -> bytes:
    """Pack the native header and two eye runs per row. Offsets belong to draw positions."""
    panel_width, panel_height = display.panel_pixels
    if panel_width < 2 or panel_width % 2 or panel_height < 1 or min(display.eye_texture_pixels) < 1:
        raise ValueError("Expected a side-by-side scanout and positive eye texture dimensions")
    positive_meters = display.lens_separation_meters, *display.panel_meters
    if not all(isfinite(value) and value > 0 for value in positive_meters):
        raise ValueError("Lens separation and panel dimensions must be positive and finite")
    if not isfinite(display.horizontal_offset_meters):
        raise ValueError("Horizontal offset must be finite")

    keys = eyes[0].keys()
    xs = sorted({x for x, _ in keys})
    ys = sorted({y for _, y in keys})
    columns, rows = len(xs) - 1, len(ys) - 1
    if (columns < 1 or rows < 1 or keys != eyes[1].keys()
            or len(keys) != len(xs) * len(ys)):
        raise ValueError("Both eyes must have the same complete grid")
    for fov in fovs:
        left, right, down, up = fov
        if not all(map(isfinite, fov)) or not (left < 0 < right and down < 0 < up):
            raise ValueError("Expected signed tangents bounding both axes")

    width_step = panel_width / (2 * columns)
    height_step = panel_height / rows
    payload = bytearray(HEADER.size + len(keys) * 2 * VERTEX.size)
    HEADER.pack_into(
        payload, 0, MESH_MAGIC, 0, display.device_model, display.headset_model, columns, rows,
        display.lens_separation_meters, display.horizontal_offset_meters, *display.panel_meters,
        *display.panel_pixels, *display.eye_texture_pixels, *fov_degrees(fovs[0]), *fov_degrees(fovs[1]),
    )
    position = HEADER.size
    for row, y in enumerate(ys):
        bottom, top = max(0, row - 1), min(rows, row + 1)
        dy = (top - bottom) * height_step
        for eye in eyes:
            for column, x in enumerate(xs):
                start, stop = max(0, column - 1), min(columns, column + 1)
                dx = (stop - start) * width_step
                clip_x, clip_y, *rgb = eye[x, y]
                if not (isclose(clip_x, 2 * column / columns - 1, abs_tol=1e-6)
                        and isclose(clip_y, 2 * row / rows - 1, abs_tol=1e-6)):
                    raise ValueError("Quest's loader reconstructs regular, untranslated clip positions")
                lower_x, upper_x = eye[xs[start], y], eye[xs[stop], y]
                lower_y, upper_y = eye[x, ys[bottom]], eye[x, ys[top]]
                green_dx = ((upper_x[4] - lower_x[4]) / dx, (upper_x[5] - lower_x[5]) / dx)
                green_dy = ((upper_y[4] - lower_y[4]) / dy, (upper_y[5] - lower_y[5]) / dy)
                if not all(map(isfinite, (*rgb, *green_dx, *green_dy))):
                    raise ValueError("Lens coordinates and their derivatives must be finite")
                VERTEX.pack_into(payload, position, *rgb, *green_dx, *green_dy)
                position += VERTEX.size
    return bytes(payload)


def mesh_from_persist(
    persist: Path, display: MeshDisplay,
) -> tuple[bytes, tuple[tuple[float, float], tuple[float, float]]]:
    """Use the original RGB samples, eye FOVs and offsets from one persist snapshot."""
    with persist.open("rb") as stream:
        volume = Volume(stream)
        config = json.loads(file_bytes(volume, "/slam/xr_device_config.json"))
        left_fov = vrx_render_tangents(config, "left")
        right_fov = vrx_render_tangents(config, "right")
        _, left = normalize_vrx_lens_grid(file_bytes(volume, "/slam/svrapi_lens_left.csv"), "left lens")
        _, right = normalize_vrx_lens_grid(file_bytes(volume, "/slam/svrapi_lens_right.csv"), "right lens")
    eyes = (unproject_vrx_lens_samples(vrx_panel_lookup(left), left_fov),
            unproject_vrx_lens_samples(vrx_panel_lookup(right), right_fov))
    left_x, left_y = config["display"]["meshOffsetLeft"]
    right_x, right_y = config["display"]["meshOffsetRight"]
    return encode_quest_mesh(eyes, (left_fov, right_fov), display), ((left_x, left_y), (right_x, right_y))


def verified_mesh_offsets(mesh: bytes, persist: Path) -> tuple[tuple[float, float], tuple[float, float]]:
    """Rebuild the exact supplied mesh and bind its runtime offsets to the same source."""
    if len(mesh) < HEADER.size:
        raise ValueError("Missing Quest distortion mesh header")
    (magic, reserved, device_model, headset_model, _, _, separation, offset,
     width, height, pw, ph, ew, eh, *_) = HEADER.unpack_from(mesh)
    if magic != MESH_MAGIC or reserved != 0:
        raise ValueError("Unexpected Quest mesh version")
    display = MeshDisplay(device_model, headset_model, (pw, ph), (ew, eh), (width, height), separation, offset)
    expected, offsets = mesh_from_persist(persist, display)
    if mesh != expected:
        raise ValueError("Supplied mesh does not match the lens calibration in persist.img")
    return offsets


def calibrated_default_fov(mesh: bytes) -> tuple[float, float, float, float]:
    """Return the right-eye left, right, up, down arguments of the native initializer."""
    left_up, left_down, left_left, left_right, right_up, right_down, right_left, right_right = HEADER.unpack_from(mesh)[-8:]
    # The stock initializer accepts one set of vertical extents and mirrors the horizontal pair.
    if (left_up, left_down, left_left, left_right) != (right_up, right_down, right_right, right_left):
        raise ValueError("Quest's default initializer requires mirrored eye FOVs")
    return right_left, right_right, right_up, right_down


def factory_eye_texture_mesh(mesh: bytes, persist: Path) -> bytes:
    """Use the same side-by-side resolution rule as Lenovo's stock QXR runtime."""
    verified_mesh_offsets(mesh, persist)
    with persist.open("rb") as stream:
        config = json.loads(file_bytes(Volume(stream), "/slam/xr_device_config.json"))
    display = config["display"]
    width, height = display["resolution"]
    if (display.get("displayModes") or type(width) is not int or type(height) is not int
            or not 0 < width // 2 < 65536 or width % 2 or not 0 < height < 65536):
        raise ValueError("Expected one Lenovo QXR side-by-side render mode")
    fields = list(HEADER.unpack_from(mesh))
    fields[12:14] = width // 2, height
    return HEADER.pack(*fields) + mesh[HEADER.size:]


def adapt_vrx_display_profile(
    library: bytes, entry: OpticalInit, fov_load: int, old_mesh: bytes, mesh: bytes,
) -> bytes:
    """Align native VRX display defaults and the existing mesh checks to one profile."""
    separation, _, panel_width, panel_height, pixels_x, pixels_y, eye_width, eye_height = (
        HEADER.unpack_from(mesh)[6:14]
    )
    if pixels_x % 2 or any(not 0 < value < 65536 for value in (pixels_x // 2, pixels_y, eye_width, eye_height)):
        raise ValueError("VRX dimensions must fit the native profile instructions")
    old_header, new_header = old_mesh[:HEADER.size], mesh[:HEADER.size]
    if mesh[HEADER.size:] != old_mesh[HEADER.size:] or old_header == new_header:
        raise ValueError("Expected updated eye dimensions with the same lens grid")
    (table,) = unpack_from("<Q", library, 32)
    segment = table + 4 * PHDR.size
    header = ProgramHeader(*PHDR.unpack_from(library, segment))
    if (header.kind != PT_LOAD or header.flags != PF_R | PF_X or header.address % PAGE
            or header.offset != table or header.size != header.memory or header.offset + header.size != len(library)
            or header.size % 4 or header.size + 12 > PAGE):
        raise ValueError("Unexpected native VRX optical segment")

    code = library[header.offset:]
    expected_copies = 2 if entry == SERVER_OPTICAL_INIT else 0
    if code.count(old_header) != expected_copies:
        raise ValueError("Unexpected mesh loader and vertex header checks")
    updated = bytearray(library[:header.offset] + code.replace(old_header, new_header))
    updated.extend(Struct("<3f").pack(panel_width / 2, panel_height, separation))
    PHDR.pack_into(updated, segment, *header._replace(size=header.size + 12, memory=header.memory + 12))

    def replace_instruction(address: int, expected: int, instruction: int) -> None:
        if unpack_from("<I", library, address)[0] != expected:
            raise ValueError(f"Unexpected native OS optical instruction at {address:#x}")
        pack_into("<I", updated, address, instruction)

    start = entry.native_init
    replace_instruction(start, 0xD280980A, 0xD280000A | eye_width << 5)
    replace_instruction(start + 0xC, 0xF2C0A80A, 0xF2C0000A | eye_height << 5)
    replace_instruction(start + 0x20, 0xD280B401, 0xD2800001 | (pixels_x // 2) << 5)
    replace_instruction(start + 0x68, 0xF2C0C801, 0xF2C00001 | pixels_y << 5)

    if entry == SERVER_OPTICAL_INIT:
        panel_adrp, width_load, height_load = 0xF0FFD669, 0xBD4FB920, 0xBD4FDD21
        ipd_adrp, ipd_load = 0x90FFD688, 0xBD41B500
    else:
        panel_adrp, width_load, height_load = 0x90FFDA69, 0xBD43F120, 0xBD441921
        ipd_adrp, ipd_load = 0x90FFDA68, 0xBD456D00

    for adrp, load, old_adrp, old_load, register, target, offset in (
        (start + 0x1C, start + 0x28, panel_adrp, width_load, 9, 0, 0),
        (start + 0x2C, start + 0x30, panel_adrp, height_load, 9, 1, 4),
        (fov_load + 0x18, fov_load + 0x24, ipd_adrp, ipd_load, 8, 0, 8),
    ):
        pages = (header.address >> 12) - (adrp >> 12)
        if not -(1 << 20) <= pages < (1 << 20):
            raise ValueError("VRX display data is outside the AArch64 ADRP range")
        replace_instruction(adrp, old_adrp, 0x90000000 | ((pages & 3) << 29)
                            | (((pages >> 2) & 0x7FFFF) << 5) | register)
        replace_instruction(load, old_load, 0xBD400000 | ((header.size + offset) // 4) << 10
                            | register << 5 | target)
    return bytes(updated)


def adapt_quest_default_fov(
    library: bytes,
    load: tuple[int, int, int],
    optical_init: OpticalInit,
    mesh: bytes,
    staging: Path,
    *,
    require_mesh: bool = False,
) -> bytes:
    """Select the calibrated VRX profile and reject unsupported optical configuration."""
    instruction, expected_adrp, expected_load = load
    if unpack_from("<2I", library, instruction) != (expected_adrp, expected_load):
        raise ValueError("Unexpected Quest v74 default FOV instructions")
    (table,) = unpack_from("<Q", library, 32)
    segment = table + 4 * PHDR.size
    header = ProgramHeader(*PHDR.unpack_from(library, segment))
    if (header.kind != PT_LOAD or header.flags != PF_R | PF_X or header.offset != table
            or header.address % PAGE or header.size != header.memory or table + header.size != len(library)):
        raise ValueError("Unexpected VRX runtime segment layout")
    data_offset = aligned(header.size, 16)
    address = header.address + data_offset
    fov = calibrated_default_fov(mesh)
    with TemporaryDirectory(prefix="vrx_optics_", dir=staging) as work:
        code = assemble_strict_optics(Path(work), address, optical_init, mesh, require_mesh)
    size = data_offset + 16 + len(code)
    if size > PAGE:
        raise ValueError("Calibrated FOV data must fit inside the existing segment page")
    pages = ((header.address + data_offset) >> 12) - (instruction >> 12)
    if not -(1 << 20) <= pages < (1 << 20):
        raise ValueError("Calibrated FOV data is outside the AArch64 ADRP range")
    adrp = 0x90000008 | ((pages & 3) << 29) | (((pages >> 2) & 0x7FFFF) << 5)
    load_q0 = 0x3DC00100 | ((data_offset // 16) << 10)
    updated = bytearray(library)
    updated.extend(bytes(data_offset - header.size))
    updated.extend(Struct("<4f").pack(*fov))
    updated.extend(code)
    PHDR.pack_into(updated, segment, *header._replace(size=size, memory=size))
    pack_into("<2I", updated, instruction, adrp, load_q0)
    write_branch(updated, optical_init.dispatch, optical_init.dispatch_instruction, address + 16)
    if require_mesh:
        write_branch(updated, 0x66A33C, 0xB9402BE8, address + 16 + 0x80)
        write_branch(updated, 0x66A3FC, 0xB0FFD041, address + 16 + 0x100)
    return bytes(updated)


def write_branch(library: bytearray, address: int, expected: int, target: int) -> None:
    """Redirect a verified aligned instruction to an in-range AArch64 branch."""
    if unpack_from("<I", library, address)[0] != expected:
        raise ValueError(f"Unexpected Quest instruction at {address:#x}")
    distance = target - address
    if distance % 4 or not -(1 << 27) <= distance < (1 << 27):
        raise ValueError("VRX optical code is outside the native branch range")
    pack_into("<I", library, address, 0x14000000 | ((distance // 4) & 0x03FFFFFF))


def assemble_strict_optics(
    staging: Path,
    address: int,
    entry: OpticalInit,
    mesh: bytes,
    require_mesh: bool,
) -> bytes:
    """Assemble the VRX selector and the compositor's required mesh check."""
    mesh_checks = ""
    if require_mesh:
        mesh_checks = f"""
.org 0x80
    ldr w8, [sp, #0x28]
    ldr w10, mesh_size
    cmp w8, w10
    b.ne invalid_mesh
    ldr x9, [sp, #0x20]
    cbz x9, invalid_mesh
    adr x10, mesh_header
    mov x11, #0
check_header:
    ldr x12, [x9, x11]
    ldr x13, [x10, x11]
    cmp x12, x13
    b.ne invalid_mesh
    add x11, x11, #8
    cmp x11, #{HEADER.size}
    b.lo check_header
    b quest_mesh_validated
invalid_mesh:
    b quest_bad_mesh
.org 0x100
    adr x2, mesh_error
    b report_error
.p2align 3
mesh_header:
    .byte {", ".join(map(str, mesh[:HEADER.size]))}
mesh_size:
    .word {len(mesh)}
mesh_error:
    .asciz "Required VRX distortion mesh is missing or its size or calibration header is invalid"
"""
    (staging / "vrx_optics.S").write_text(f"""\
.text
.global vrx_optics
vrx_optics:
    sub sp, sp, #96
    adr x0, model_property
    mov x1, sp
    bl quest_property_get
    ldr w8, [sp]
    add sp, sp, #96
    cmp w0, #3
    b.ne invalid_model
    ldr w9, vrx_model
    cmp w8, w9
    b.ne invalid_model
    mov w0, #4
    adr x1, optics_tag
    adr x2, selection
    bl quest_log_print
    b quest_native_init
invalid_model:
    adr x2, model_error
report_error:
    mov x0, xzr
    adr x1, optics_tag
    bl quest_log_assert
    brk #0
{mesh_checks}
.p2align 2
vrx_model:
    .word 0x00585256
model_property:
    .asciz "ro.product.odm.model"
optics_tag:
    .asciz "VRXOptics"
selection:
    .asciz "Selected the calibrated VRX optical profile"
model_error:
    .asciz "Cannot select a calibrated optical profile for the current ODM model"
""", encoding="ascii")
    symbols = {
        "quest_property_get": entry.property_get,
        "quest_log_print": entry.log_print,
        "quest_log_assert": entry.log_assert,
        "quest_native_init": entry.native_init,
        "quest_bad_mesh": 0x66A3C8,
        "quest_mesh_validated": 0x66A348,
    }
    run(NDK / "clang.exe", staging, "--target=aarch64-linux-android32", "-c",
        "vrx_optics.S", "-o", "vrx_optics.o")
    run(NDK / "ld.lld.exe", staging, f"--Ttext={address + 16:#x}", "--entry=vrx_optics", "--no-relax",
        *(f"--defsym={name}={value:#x}" for name, value in symbols.items()), "-o", "vrx_optics.elf", "vrx_optics.o")
    run(NDK / "llvm-objcopy.exe", staging, "-O", "binary", "--only-section=.text",
        "vrx_optics.elf", "vrx_optics.o.bin")
    return (staging / "vrx_optics.o.bin").read_bytes()


def assemble_position_offset(
    staging: Path, entry: int, header: bytes, offsets: tuple[tuple[float, float], tuple[float, float]],
) -> bytes:
    """Assemble the lens-offset hook at its final address in the runtime."""
    if len(header) != HEADER.size or not all(isfinite(value) for pair in offsets for value in pair):
        raise ValueError("Invalid mesh header or eye offsets")
    # Test the header without touching NZCV. The unmodified store only writes the Y coordinate.
    checks = "\n".join(
        f"    ldr x10, [x8, #{offset}]\n    ldr x11, [x9, #{offset}]\n"
        "    eor x10, x10, x11\n    cbnz x10, restore"
        for offset in range(0, HEADER.size, 8)
    )
    full = (*offsets[0], *offsets[1])
    split = (offsets[0][0] / 2, offsets[0][1], offsets[1][0] / 2, offsets[1][1])
    (staging / "vrx_position.S").write_text(f"""\
.text
.global vrx_position
vrx_position:
    str s0, [x0, #4]
    stp x8, x9, [sp, #-64]!
    stp x10, x11, [sp, #16]
    stp q0, q1, [sp, #32]
    ldur w8, [x29, #-0xc0]
    tbnz w8, #0, restore
    ldr x8, [sp, #0xb8]
    adr x9, mesh_header
{checks}
    lsr w9, w26, #1
    cbnz w9, restore
    adr x8, mesh_offsets
    and w9, w19, #2
    add x8, x8, w9, uxtw #3
    add x8, x8, w26, uxtw #3
    mrs x11, fpsr
    ldr s0, [x0]
    ldr s1, [x8]
    fadd s0, s0, s1
    str s0, [x0]
    ldr s0, [x0, #4]
    ldr s1, [x8, #4]
    fadd s0, s0, s1
    str s0, [x0, #4]
    msr fpsr, x11
restore:
    ldp q0, q1, [sp, #32]
    ldp x10, x11, [sp, #16]
    ldp x8, x9, [sp], #64
    b quest_resume
.p2align 3
mesh_header:
    .byte {", ".join(map(str, header))}
mesh_offsets:
    .float {", ".join(map(str, (*full, *split)))}
""", encoding="ascii")
    run(NDK / "clang.exe", staging, "--target=aarch64-linux-android32", "-c",
        "vrx_position.S", "-o", "vrx_position.o")
    run(NDK / "ld.lld.exe", staging, f"--Ttext={entry:#x}", "--entry=vrx_position", "--no-relax",
        f"--defsym=quest_resume={VERTEX_POSITION_STORE + 4:#x}", "-o", "vrx_position.elf", "vrx_position.o")
    run(NDK / "llvm-objcopy.exe", staging, "-O", "binary", "--only-section=.text",
        "vrx_position.elf", "vrx_position.bin")
    return (staging / "vrx_position.bin").read_bytes()


def adapt_quest_mesh_positions(
    runtime: bytes, mesh: bytes, offsets: tuple[tuple[float, float], tuple[float, float]], staging: Path,
    *, bundled: bool = False,
) -> bytes:
    """Extend the existing VRX runtime code segment and adapt only the selected mesh."""
    if sha256(runtime).hexdigest() not in {GUARDIAN_RUNTIME_SHA256, FACE_EYE_DISABLED_RUNTIME_SHA256}:
        raise ValueError("Expected a verified VRX Guardian runtime with the same executable layout")
    if len(mesh) < HEADER.size:
        raise ValueError("Missing Quest distortion mesh header")
    magic, _, _, _, columns, rows = unpack_from("<IIQQII", mesh)
    expected_bytes = HEADER.size + 2 * VERTEX.size * (columns + 1) * (rows + 1)
    if magic != MESH_MAGIC or not columns or not rows or len(mesh) != expected_bytes:
        raise ValueError("Invalid Quest distortion mesh")
    if unpack_from("<I", runtime, VERTEX_POSITION_STORE)[0] != 0xBD000400:
        raise ValueError("Unexpected Quest vertex position store")

    (table,) = unpack_from("<Q", runtime, 32)
    segment = table + 4 * PHDR.size
    header = ProgramHeader(*PHDR.unpack_from(runtime, segment))
    if (header.kind != PT_LOAD or header.flags != PF_R | PF_X or header.offset != table
            or header.size != header.memory or header.offset + header.size != len(runtime)):
        raise ValueError("Unexpected existing VRX executable segment")
    code_offset = aligned(len(runtime), 16)
    entry = header.address + code_offset - header.offset
    stub = assemble_position_offset(staging, entry, mesh[:HEADER.size], offsets)
    mesh_location = entry + len(stub)
    if bundled:
        stub += APEX_MESH_LOCATION.encode("ascii") + b"\0"
    size = code_offset + len(stub) - header.offset
    distance = entry - VERTEX_POSITION_STORE
    if size > PAGE or distance % 4 or not -(1 << 27) <= distance < (1 << 27):
        raise ValueError("Mesh offset hook would leave the existing executable page or branch range")
    updated = bytearray(runtime)
    updated.extend(bytes(code_offset - len(runtime)))
    updated.extend(stub)
    PHDR.pack_into(updated, segment, *header._replace(size=size, memory=size))
    pack_into("<I", updated, VERTEX_POSITION_STORE, 0x14000000 | ((distance // 4) & 0x03FFFFFF))
    if bundled:
        # Preserve the property reader and its explicit override. Extend only its default argument.
        if unpack_from("<2I", runtime, DISTORTION_DEFAULT) != (0xF0FFD641, 0x911C2C21):
            raise ValueError("Unexpected default file argument in the runtime")
        pages = (mesh_location >> 12) - (DISTORTION_DEFAULT >> 12)
        if not -(1 << 20) <= pages < (1 << 20):
            raise ValueError("Mesh path is outside the AArch64 ADRP range")
        adrp = 0x90000001 | ((pages & 3) << 29) | (((pages >> 2) & 0x7FFFF) << 5)
        add = 0x91000021 | ((mesh_location & 0xFFF) << 10)
        pack_into("<2I", updated, DISTORTION_DEFAULT, adrp, add)
    return bytes(updated)


def main() -> None:
    """Read stock calibration and write a standalone mesh for runtime integration."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("persist", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--device-model", type=lambda value: int(value, 0), required=True)
    parser.add_argument("--headset-model", type=lambda value: int(value, 0), required=True)
    parser.add_argument("--panel-pixels", type=int, nargs=2, required=True)
    parser.add_argument("--eye-texture", type=int, nargs=2, required=True)
    parser.add_argument("--panel-mm", type=float, nargs=2, required=True)
    parser.add_argument("--lens-separation-mm", type=float, required=True)
    parser.add_argument("--horizontal-offset-mm", type=float, required=True)
    parser.add_argument("--runtime", type=Path, help="Verified Guardian libvrruntimeservice.so")
    parser.add_argument("--runtime-output", type=Path, help="Write a runtime that applies these eye offsets")
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(HERE) or output.suffix != ".bin":
        parser.error("Choose a .bin output inside the ROM project")
    if bool(args.runtime) != bool(args.runtime_output):
        parser.error("Provide --runtime and --runtime-output together")
    runtime_output = args.runtime_output.resolve() if args.runtime_output else None
    if runtime_output and (not runtime_output.is_relative_to(HERE) or runtime_output.suffix != ".so"):
        parser.error("Choose a .so runtime output inside the ROM project")
    if output.exists() or (runtime_output and runtime_output.exists()):
        parser.error("Choose new output files")
    display = MeshDisplay(args.device_model, args.headset_model, tuple(args.panel_pixels),
                          tuple(args.eye_texture), tuple(mm / 1000 for mm in args.panel_mm),
                          args.lens_separation_mm / 1000, args.horizontal_offset_mm / 1000)
    mesh, offsets = mesh_from_persist(args.persist, display)
    report = {"file": str(output), "size": len(mesh), "sha256": sha256(mesh).hexdigest(), "draw_offsets": offsets}
    if runtime_output:
        with TemporaryDirectory(prefix="vrx_mesh_", dir=HERE) as work:
            adapted = adapt_quest_mesh_positions(args.runtime.read_bytes(), mesh, offsets, Path(work))
        with runtime_output.open("xb") as stream:
            stream.write(adapted)
        report.update(runtime=str(runtime_output), runtime_sha256=sha256(adapted).hexdigest())
    with output.open("xb") as stream:
        stream.write(mesh)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
