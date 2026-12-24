"""Provide the fixed VRX IPD through the locked v74 IAD HIDL/FMQ server."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile

import stage_android_sdk as ndk
from vrx_ext4 import Volume, attrs
from vrx_sources import BOARD, PRO, Q3, ROOT, factory

NAME = "vrx-iad"
PROGRAM = "/bin/" + NAME
LIB = "/lib64/libiad.so"
RC = "/etc/init/" + NAME + ".rc"
SOURCE_BINARY = "/bin/hw/vendor.oculus.hardware.sensors@1.0-iad"
SOURCE_LIB = "/lib64/libiad.so"
PACKAGE = "vendor.oculus.hardware.sensors"
ENDPOINT = PACKAGE + "::IIad"
EXEC_LABEL = b"u:object_r:vrx_iad_exec:s0"
LIB_LABEL = b"u:object_r:vrx_iad_lib:s0"
SERVICE_SOURCE = ROOT / "src/hardware/vrx_iad_service.S"
GETTER_SOURCE = ROOT / "src/hardware/vrx_iad_getter.S"
LIBRARY_SOURCE = ROOT / "src/hardware/vrx_iad_library.S"
RC_SOURCE = ROOT / "src/hardware/vrx-iad.rc"
CIL_SOURCE = ROOT / "src/hardware/vrx_iad.cil"

ORIGINAL_SERVICE_SHA = "7863a80edb85ea1875ead24b73bc30ffd0b3fb1b51eb8f927ba7fc17a4f0ee53"
ORIGINAL_LIB_SHA = "a17afa5674103f2a82b8143a2ce8d010defe5ac2f53a4b203d06e3e173887193"
PATCHED_SERVICE_SHA = "2bd1c6c9de53dab2c3234d3f67688c9c13fb7c1a08f255b46d45c2c628b43615"
PATCHED_LIB_SHA = "1fae60107d6a0f34a01011d597e77a4a0c8f5a9b34220f3db2d70fb7f05abad1"

IAD_FIXED_BITS = 0x3D83126F
RENDER_FRACTION_BITS = 0x3F1212D7
MIPI_PADDING = 0
EXPECTED_RENDER_OFFSET_PX = 979
CONSTRUCTOR = 0x2054
GETTER = 0x2744
CAVE_END = 0x2F20
RX_LIMIT = 0x3000
VTABLE_SUB = 0x3040
IAD_PROPERTIES_CTOR = 0x2C80
OPERATOR_NEW_ARRAY = 0x2C90
SPLIT_SETTER = 0x2D60
ORIGINAL_CONSTRUCTOR_PREFIX = "ff8303d1e923076dfd7b08a9fc6f09a9"
ORIGINAL_GETTER_PREFIX = "fd7bbea9f30b00f9fd030091f30300aa"
GET_IAD_FROM_PROPERTY = 0xA6E8
ORIGINAL_PROPERTY_READER_PREFIX = "ff0302d1fd7b05a9f53300f9f44f07a9"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _assemble(source: Path, entry_symbol: str, entry: int, symbols: dict[str, int]) -> bytes:
    tools = ndk.SDK / ndk.LLVM / "bin"
    with tempfile.TemporaryDirectory(prefix=".vrx-iad-", dir=ROOT / "out") as temporary:
        work = Path(temporary)
        environment = dict(os.environ, TMP=str(work), TEMP=str(work))

        def run(*arguments: object) -> None:
            subprocess.run([str(argument) for argument in arguments], cwd=work, env=environment,
                           timeout=120, check=True)

        run(tools / "clang.exe", "--target=aarch64-linux-android32", "-c", source, "-o", "part.o")
        args = [tools / "ld.lld.exe", f"--Ttext={entry:#x}", f"--entry={entry_symbol}",
                "--no-relax", "-o", "part.elf", "part.o"]
        args += [f"--defsym={name}={value:#x}" for name, value in symbols.items()]
        run(*args)
        run(tools / "llvm-objcopy.exe", "-O", "binary", "--only-section=.text",
            "part.elf", "part.bin")
        return (work / "part.bin").read_bytes()


def fixed_profile(sources, config: dict) -> dict:
    """Read only the VRX optical-center geometry needed for the fixed IAD."""
    _verify_locked_split_recipe(sources)
    with (factory.BLOBS / factory.PERSIST).open("rb") as stream:
        volume = Volume(stream)
        with volume.inode_at("/slam/xr_device_config.json").open() as data:
            device = json.loads(data.read(), object_pairs_hook=factory.unique_fields)
    frustum = device["frustum"]
    left = tuple(map(float, frustum["leftFrustumPosition"]))
    right = tuple(map(float, frustum["rightFrustumPosition"]))
    _require(len(left) == len(right) == 3 and abs(left[1]) < 1e-9 and abs(left[2]) < 1e-9
             and abs(right[1]) < 1e-9 and abs(right[2]) < 1e-9 and left[0] < 0 < right[0],
             "Unexpected VRX optical-center calibration")
    iad = right[0] - left[0]
    bits, = struct.unpack("<I", struct.pack("<f", iad))
    _require(abs(iad - 0.064) < 1e-6 and bits == IAD_FIXED_BITS,
             "VRX fixed IAD changed; regenerate the assembly constants")
    _require(config["display"]["eyes"] == 2 and config["display"]["eye_width"] == 2280
             and config["display"]["eye_height"] == 2280,
             "VRX split-panel geometry changed")
    panel = _panel_geometry(sources, config)

    # Quest Pro and Quest 3 use the same 0.5705999732f render fraction in their
    # split-panel IAD services. Their bootloader fallback values equal
    # floor((1 - fraction) * (driver_width - padding) + 0.5):
    #   Pro:   floor((1 - 0.5706) * (1824 - 24) + 0.5) = 773
    #   Quest 3: floor((1 - 0.5706) * (2064 - 0) + 0.5) = 886
    # VRX inherits the split-panel fraction, derives zero padding because its
    # driver outputs the full configured 2280-pixel eye width, and computes 979.
    fraction = struct.unpack("<f", struct.pack("<I", RENDER_FRACTION_BITS))[0]
    offset = int((1.0 - fraction) * (panel["driver_width"] - MIPI_PADDING) + 0.5)
    _require(offset == EXPECTED_RENDER_OFFSET_PX,
             "VRX split-panel render offset changed; regenerate the IAD recipe")
    return {
        "left_frustum_x_m": left[0],
        "right_frustum_x_m": right[0],
        "iad_m": iad,
        "iad_float_bits": f"0x{bits:08x}",
        "panel_layout": "split",
        "panel_pixels": [config["display"]["eye_width"], config["display"]["eye_height"]],
        "panel_count": config["display"]["eyes"],
        "panel_driver_pixels": [panel["driver_width"], panel["driver_height"]],
        "panel_physical_mm": [panel["physical_width_mm"], panel["physical_height_mm"]],
        "panel_framerate_hz": panel["framerate_hz"],
        "render_fraction": fraction,
        "render_fraction_bits": f"0x{RENDER_FRACTION_BITS:08x}",
        "mipi_padding": MIPI_PADDING,
        "render_offset_px": offset,
        "render_fraction_basis": (
            "locked Quest Pro and Quest 3 split-panel v74 IAD constructors"
        ),
        "source": (
            "locked VRX factory xr_device_config.json and S1154 TCL 2280p "
            "panel timing in dtbo_b.img"
        ),
        "device_verified": False,
    }


def _panel_geometry(sources, config: dict) -> dict:
    """Bind IAD padding to the actual S1154 panel driver timing."""
    import struct as fdt_struct

    from vrx_board_tree import tree

    table = sources.source(BOARD + "/partitions/dtbo_b.img").read_bytes()
    magic, size, header, stride, count, offset, _, version = fdt_struct.unpack_from(">8I", table)
    _require((magic, header, stride, version) == (0xD7B7AB1E, 32, 32, 0)
             and header <= offset <= offset + stride * count <= size <= len(table),
             "Unexpected VRX DTBO table")
    target = "qcom,mdss_dsi_tcl_2280p_90fps_dsc_video"
    rows = []
    for index in range(count):
        length, start = fdt_struct.unpack_from(">II", table, offset + stride * index)
        _require(start >= offset + stride * count and start + length <= size,
                 "Invalid VRX DTBO overlay bounds")
        overlay = tree(table[start:start + length])
        for path, node in overlay.items():
            if (not path.startswith("/fragment") or "/__overlay__/" not in path
                    or path.rsplit("/", 1)[-1] != target):
                continue
            timing_path = path + "/qcom,mdss-dsi-display-timings/timing@0"
            timing = overlay.get(timing_path)
            _require(timing is not None, "VRX TCL panel timing is missing")
            values = {}
            for key, number in (
                ("driver_width", "qcom,mdss-dsi-panel-width"),
                ("driver_height", "qcom,mdss-dsi-panel-height"),
                ("physical_width_mm", "qcom,mdss-pan-physical-width-dimension"),
                ("physical_height_mm", "qcom,mdss-pan-physical-height-dimension"),
                ("framerate_hz", "qcom,mdss-dsi-panel-framerate"),
            ):
                source = node if key.startswith("physical_") else timing
                raw = source.get(number)
                _require(raw is not None and len(raw) == 4, "Incomplete VRX TCL panel timing")
                values[key] = fdt_struct.unpack(">I", raw)[0]
            rows.append(values)
    _require(rows and all(row == rows[0] for row in rows),
             "VRX TCL panel timing differs across DTBO candidates")
    panel = rows[0]
    _require(panel["driver_width"] == config["display"]["eye_width"] == 2280
             and panel["driver_height"] == config["display"]["eye_height"] == 2280
             and panel["physical_width_mm"] == panel["physical_height_mm"] == 52
             and panel["framerate_hz"] == 90,
             "VRX TCL panel geometry changed")
    # The driver's active timing width equals the configured eye width. There
    # are no extra MIPI pixels to hide, unlike Quest Pro's 24-pixel padding.
    _require(panel["driver_width"] - config["display"]["eye_width"] == MIPI_PADDING,
             "VRX TCL panel MIPI padding changed")
    return panel


def _verify_locked_split_recipe(sources) -> None:
    """Record why VRX inherits the locked split-panel software geometry."""
    pro = sources.read(PRO, "odm", SOURCE_BINARY)
    quest3 = sources.read(Q3, "odm", SOURCE_BINARY)
    words = lambda data, offsets: tuple(
        struct.unpack_from("<I", data, offset)[0] for offset in offsets
    )
    # Both constructors materialize the same 0.5705999732f in s0 before
    # calling IadSensorHandler. Their differing padding follows the panel.
    _require(words(pro, (0x2AE8, 0x2AEC)) == (0x52825AE8, 0x72A7E248)
             and words(quest3, (0x40A8, 0x40B0)) == (0x52825AE8, 0x72A7E248),
             "Locked split-panel render fraction changed")
    _require(words(pro, (0x2AF4,)) == (0x52800301,)
             and words(quest3, (0x33AC,)) == (0xB81CC3BF,),
             "Locked split-panel padding inputs changed")


def _verify_patched_semantics(patched: bytes) -> dict:
    """Execute the patched constructor/getter with the locked IadProperties ABI."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM
    from unicorn.arm64_const import (
        UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP,
        UC_ARM64_REG_X0, UC_ARM64_REG_X1,
    )

    memory_size = 0x20000
    obj = 0x10000
    heap = 0x11000
    stack = 0x12F00
    sentinel = 0x13000
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0, memory_size)
    cpu.mem_write(0, patched)

    def invoke(address: int, limit: int = 400) -> None:
        cpu.reg_write(UC_ARM64_REG_SP, stack)
        cpu.reg_write(UC_ARM64_REG_LR, sentinel)
        cpu.emu_start(address, sentinel, count=limit)
        _require(cpu.reg_read(UC_ARM64_REG_PC) == sentinel,
                 "Patched IAD code escaped the reviewed control flow")

    def hook(cpu, address, _size, _user):
        if address == sentinel:
            cpu.emu_stop()
        elif address == IAD_PROPERTIES_CTOR:
            cpu.mem_write(cpu.reg_read(UC_ARM64_REG_X0), bytes(24))
            cpu.reg_write(UC_ARM64_REG_PC, cpu.reg_read(UC_ARM64_REG_LR))
        elif address == OPERATOR_NEW_ARRAY:
            cpu.mem_write(heap, bytes(16))
            cpu.reg_write(UC_ARM64_REG_X0, heap)
            cpu.reg_write(UC_ARM64_REG_PC, cpu.reg_read(UC_ARM64_REG_LR))
        elif address == SPLIT_SETTER:
            target = cpu.reg_read(UC_ARM64_REG_X0)
            source = cpu.reg_read(UC_ARM64_REG_X1)
            # The locked setter copies the 16-byte split payload to
            # IadProperties+4 after the empty-union constructor sets tag 0.
            cpu.mem_write(target + 4, bytes(cpu.mem_read(source, 16)))
            cpu.reg_write(UC_ARM64_REG_X0, target)
            cpu.reg_write(UC_ARM64_REG_PC, cpu.reg_read(UC_ARM64_REG_LR))

    cpu.hook_add(UC_HOOK_CODE, hook)
    cpu.mem_write(obj, bytes(0xB0))
    cpu.reg_write(UC_ARM64_REG_X0, obj)
    invoke(CAVE_END)
    properties = bytes(cpu.mem_read(obj + 0x7C, 24))
    _require(properties[0] == 0 and properties[1:4] == bytes(3),
             "Patched IAD constructor did not select the split-panel union")
    fields = struct.unpack_from("<ffffI", properties, 4)
    _require(fields == (struct.unpack("<f", struct.pack("<I", RENDER_FRACTION_BITS))[0],
                        struct.unpack("<f", struct.pack("<I", IAD_FIXED_BITS))[0],
                        struct.unpack("<f", struct.pack("<I", IAD_FIXED_BITS))[0],
                        0.0, MIPI_PADDING),
             "Patched IAD constructor wrote unexpected split-panel properties")
    current, = struct.unpack("<I", bytes(cpu.mem_read(obj + 0xA0, 4)))
    fd, = struct.unpack("<i", bytes(cpu.mem_read(obj + 0xA4, 4)))
    array, = struct.unpack("<Q", bytes(cpu.mem_read(obj + 0x98, 8)))
    _require(current == IAD_FIXED_BITS and fd == -1 and array == heap
             and bytes(cpu.mem_read(heap, 16)) == bytes(16),
             "Patched IAD constructor left inconsistent handler state")

    cpu.reg_write(UC_ARM64_REG_X0, 0)
    invoke(GETTER, 20)
    result = cpu.reg_read(UC_ARM64_REG_X0)
    _require(result == (1 << 32) | IAD_FIXED_BITS,
             "Patched IAD getter did not return optional{0.064 m}")
    return {
        "result": "split-panel properties and optional<float> checked",
        "union_discriminator": 0,
        "property_float_bits": [
            f"0x{RENDER_FRACTION_BITS:08x}",
            f"0x{IAD_FIXED_BITS:08x}",
            f"0x{IAD_FIXED_BITS:08x}",
            "0x00000000",
        ],
        "property_padding_px": MIPI_PADDING,
        "optional_valid": True,
    }


def _patch(original: bytes) -> tuple[bytes, dict]:
    _require(digest(original) == ORIGINAL_SERVICE_SHA, "Unexpected locked Quest Pro IAD HAL")
    _require(original[CONSTRUCTOR:CONSTRUCTOR + 16].hex() == ORIGINAL_CONSTRUCTOR_PREFIX,
             "Unexpected IAD handler constructor")
    _require(original[GETTER:GETTER + 16].hex() == ORIGINAL_GETTER_PREFIX,
             "Unexpected IAD ADC getter")
    _require(not any(original[CAVE_END:RX_LIMIT]), "IAD RX padding is not empty")
    constructor = _assemble(
        SERVICE_SOURCE, "vrx_iad_constructor", CAVE_END,
        {"vtable_sub": VTABLE_SUB, "iad_properties_ctor": IAD_PROPERTIES_CTOR,
         "operator_new_array": OPERATOR_NEW_ARRAY, "split_properties_setter": SPLIT_SETTER},
    )
    getter = _assemble(GETTER_SOURCE, "vrx_iad_getter", GETTER, {})
    _require(len(getter) == 16, "Unexpected fixed-IAD getter size")
    _require(bool(constructor) and CAVE_END + len(constructor) <= RX_LIMIT,
             "VRX IAD constructor does not fit the RX page gap")

    out = bytearray(original)
    out[GETTER:GETTER + len(getter)] = getter
    out[CAVE_END:CAVE_END + len(constructor)] = constructor
    delta = CAVE_END - CONSTRUCTOR
    _require(delta > 0 and delta % 4 == 0 and delta < 1 << 27,
             "IAD constructor branch is out of range")
    struct.pack_into("<I", out, CONSTRUCTOR, 0x14000000 | (delta >> 2))

    phoff, = struct.unpack_from("<Q", out, 32)
    phentsize, phnum = struct.unpack_from("<HH", out, 54)
    found = []
    for index in range(phnum):
        slot = phoff + index * phentsize
        kind, flags, offset, vaddr, _, filesz, memsz, alignment = struct.unpack_from(
            "<IIQQQQQQ", out, slot)
        if kind == 1 and flags == 5 and offset == 0x2000 and vaddr == 0x2000:
            found.append((slot, filesz, memsz, alignment))
    _require(len(found) == 1, "Unexpected IAD executable segment")
    slot, filesz, memsz, alignment = found[0]
    _require(filesz == memsz == 0xF20 and 0x2000 + filesz == CAVE_END,
             "Unexpected IAD executable segment size")
    new_size = filesz + len(constructor)
    _require(new_size <= 0x1000, "IAD adapter overlaps the writable segment")
    struct.pack_into("<QQ", out, slot + 32, new_size, new_size)

    patched = bytes(out)
    machine_contract = _verify_patched_semantics(patched)
    return patched, {
        "source": "locked Quest Pro v74 IAD HAL with VRX fixed-calibration adapter",
        "original_service_sha256": ORIGINAL_SERVICE_SHA,
        "patched_service_sha256": digest(patched),
        "original_lib_sha256": ORIGINAL_LIB_SHA,
        "constructor_call_site": f"0x{CONSTRUCTOR:x}",
        "constructor_cave": f"0x{CAVE_END:x}",
        "getter_site": f"0x{GETTER:x}",
        "constructor_bytes": len(constructor),
        "machine_contract": machine_contract,
        "scope": (
            "Keep the locked v74 HIDL/FMQ IAD server and replace the mechanical "
            "ADC backend with VRX's fixed 0.064 m optical-center spacing and "
            "full-width split-panel geometry."
        ),
    }


def adapt(original: bytes) -> tuple[bytes, dict]:
    patched, details = _patch(original)
    _require(PATCHED_SERVICE_SHA and digest(patched) == PATCHED_SERVICE_SHA,
             "Patched IAD service digest mismatch")
    return patched, details


def adapt_library(original: bytes) -> tuple[bytes, dict]:
    """Disable only the stock debug-property override in libiad.so."""
    _require(digest(original) == ORIGINAL_LIB_SHA, "Unexpected locked IAD server library")
    _require(original[GET_IAD_FROM_PROPERTY:GET_IAD_FROM_PROPERTY + 16].hex()
             == ORIGINAL_PROPERTY_READER_PREFIX,
             "Unexpected IAD debug-property reader")
    code = _assemble(LIBRARY_SOURCE, "vrx_iad_disable_mock_override",
                     GET_IAD_FROM_PROPERTY, {})
    _require(len(code) == 8, "Unexpected IAD debug override stub size")
    out = bytearray(original)
    out[GET_IAD_FROM_PROPERTY:GET_IAD_FROM_PROPERTY + len(code)] = code
    patched = bytes(out)
    _require(PATCHED_LIB_SHA and digest(patched) == PATCHED_LIB_SHA,
             "Patched IAD library digest mismatch")
    return patched, {
        "original_lib_sha256": ORIGINAL_LIB_SHA,
        "patched_lib_sha256": PATCHED_LIB_SHA,
        "property_reader_site": f"0x{GET_IAD_FROM_PROPERTY:x}",
        "scope": (
            "Return an empty optional from IadSensorHandler::getIadFromSystemProperty "
            "so vendor.ovr.mock_iad cannot replace VRX fixed factory optics."
        ),
    }


def install(fs, sources, config: dict) -> dict:
    original = sources.read(PRO, "odm", SOURCE_BINARY)
    patched, details = adapt(original)
    library, library_details = adapt_library(sources.read(PRO, "odm", SOURCE_LIB))
    program_meta = attrs(fs.volume.inode_at("/bin/trackingservice"))
    library_meta = attrs(fs.volume.inode_at("/lib64/libosutils.so"))
    rc_meta = attrs(fs.volume.inode_at("/etc/init/trackingservice.rc"))
    fs.write(PROGRAM, patched, (*program_meta[:3], EXEC_LABEL + b"\0"))
    fs.write(LIB, library, (*library_meta[:3], LIB_LABEL + b"\0"))
    fs.write(RC, RC_SOURCE.read_bytes(), rc_meta)
    details["library_patch"] = library_details
    details.update(fixed_profile(sources, config))
    details["program"] = "/system_ext" + PROGRAM
    details["library"] = "/system_ext" + LIB
    details["service_registered_verified"] = False
    return details


def inspect(fs, sources, config: dict) -> dict:
    expected, details = adapt(sources.read(PRO, "odm", SOURCE_BINARY))
    expected_library, library_details = adapt_library(
        sources.read(PRO, "odm", SOURCE_LIB)
    )
    _require(fs.read("", "system_ext", PROGRAM) == expected,
             "Installed IAD service differs from the reviewed fixed-calibration adapter")
    _require(fs.read("", "system_ext", LIB) == expected_library,
             "Installed IAD library differs from the reviewed fixed-calibration adapter")
    _require(fs.read("", "system_ext", RC) == RC_SOURCE.read_bytes(),
             "Installed IAD init stanza differs")
    _require(attrs(fs.volume("", "system_ext").inode_at(PROGRAM))[3] == EXEC_LABEL + b"\0",
             "IAD executable label mismatch")
    _require(attrs(fs.volume("", "system_ext").inode_at(LIB))[3] == LIB_LABEL + b"\0",
             "IAD library label mismatch")
    details["library_patch"] = library_details
    details.update(fixed_profile(sources, config))
    details.update(service_registered_verified=False, device_verified=False)
    return details
