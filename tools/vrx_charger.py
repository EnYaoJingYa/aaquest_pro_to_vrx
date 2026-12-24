"""Keep the S1154 off-mode display path together, independent of Quest XR."""
from __future__ import annotations

import struct

from vrx_ext4 import attrs
from vrx_sources import BOARD

PROGRAM = "/system/bin/charger"
RES = "/etc/res/"
IMAGES = RES + "images/charger/"
ANIMATION = RES + "values/charger/animation.txt"
SPLIT = b"ro.charger.draw_split_screen=1"
SIZES = {"battery_scale.png": (360, 3348), "battery_scale2.png": (240, 2232)}
PRO_ROTATION = b"ro.minui.default_rotation=ROTATION_CUSTOM"
FORMAT = b"ro.minui.pixel_format=RGBX_8888"
PRO_BOOT_DISPLAY = (
    b"ro.boot.bootloader_screen_rotation=201",
    b"ro.boot.bootloader_ipd_offset=773",
    b"ro.boot.bootloader_mipi_padding=24",
)


def product_config(fs, data: bytes, iad: dict) -> bytes:
    """Clear Pro configuration sources that would take precedence over the board's assets."""
    lines = data.splitlines(keepends=True)
    for line in (PRO_ROTATION, FORMAT):
        if lines.count(line + b"\n") != 1:
            raise ValueError("Unexpected Pro charger property")
        lines.remove(line + b"\n")
    for line in PRO_BOOT_DISPLAY:
        if lines.count(line + b"\n") != 1:
            raise ValueError("Unexpected Pro boot display property")
        lines.remove(line + b"\n")
    if b"animation: 3 2 charger/battery_scale" not in fs.original(ANIMATION):
        raise ValueError("Unrecognized Pro charger animation")
    for name in (ANIMATION, IMAGES + "battery_scale.png", IMAGES + "battery_fail.png"):
        fs.remove(name)
    for directory in (IMAGES.rstrip("/"), RES + "values/charger", RES + "values"):
        fs.remove_empty(directory)
    # images/font.png is shared; only the charger directories are retired.
    # Give vr_bootanimation the same split-panel fallback that vrx-iad reports
    # before the HIDL service is connected. Both values come from vrx_iad's
    # checked VRX panel-persist/DTBO profile.
    if iad["render_fraction_bits"] != "0x3f1212d7" or iad["mipi_padding"] != 0:
        raise ValueError("Unexpected VRX IAD display profile")
    return (b"".join(lines).rstrip(b"\n") + b"\n" +
            f"ro.boot.bootloader_ipd_offset={iad['render_offset_px']}\n".encode() +
            f"ro.boot.bootloader_mipi_padding={iad['mipi_padding']}\n".encode())


def validate_program(data: bytes) -> None:
    for marker in (b"/sys/module/msm_drm/parameters/dsi_display0", b"charger/battery_scale2.png",
                   b"qcom,mdss_dsi_tcl_2280p_90fps_dsc_video:", b"ro.charger.draw_split_screen"):
        if marker not in data:
            raise ValueError("Expected S1154 panel selection support")


def install(fs, sources, properties: bytes) -> bytes:
    """Use only the original board charger from the locked S1154 system image."""
    stock = sources.read(BOARD, "system", "/system/build.prop")
    if (stock.splitlines().count(SPLIT) != 1 or b"ro.charger.draw_split_screen=" in properties
            or b"ro.charger.enable_suspend=true" not in properties.splitlines()
            or FORMAT not in sources.read(BOARD, "vendor", "/default.prop").splitlines()):
        raise ValueError("Board charger configuration changed")
    program = sources.read(BOARD, "system", PROGRAM)
    validate_program(program)
    fs.write(PROGRAM, program)
    for name in SIZES:
        path = "/system" + IMAGES + name
        data = sources.read(BOARD, "system", path)
        # Both scales are selected by S1154 itself; do not rotate either asset separately.
        meta = None if name == "battery_scale.png" else attrs(fs.volume.inode_at("/system" + IMAGES + "battery_scale.png"))
        fs.write(path, data, meta)
    fail = "/system" + IMAGES + "battery_fail.png"
    if fs.original(fail) != sources.read(BOARD, "system", fail):
        raise ValueError("Different failure icon in Pro system")
    return properties.rstrip(b"\n") + b"\n" + SPLIT + b"\n"


def inspect_charger(fs, sources, props, imports) -> dict:
    """Reject split ownership across the two products or mismatched resources."""
    for name, value in (("ro.charger.draw_split_screen", [["system/system/build.prop", "1"]]),
                        ("ro.minui.pixel_format", [["vendor/default.prop", "RGBX_8888"]]),
                        ("ro.minui.default_rotation", None)):
        if props.get(name) != value:
            raise ValueError("Mixed charger properties: " + name)
    if props.get("ro.boot.bootloader_screen_rotation") is not None:
        raise ValueError("Pro boot display rotation remains")
    for name, value in (("ro.boot.bootloader_ipd_offset", "979"),
                        ("ro.boot.bootloader_mipi_padding", "0")):
        if props.get(name) != [["product/etc/build.prop", value]]:
            raise ValueError("Unexpected VRX boot display property: " + name)
    for path in (ANIMATION, IMAGES + "battery_scale.png", IMAGES + "battery_fail.png"):
        try:
            fs.volume("", "product").inode_at(path)
        except FileNotFoundError:
            continue
        raise ValueError("Unexpected charger resource overlay: " + path)
    rc = fs.read("", "vendor", "/etc/init/hw/init.qcom.rc")
    if rc.splitlines().count(b"service charger /system/bin/charger") != 1:
        raise ValueError("Unexpected charger service")
    program = fs.read("", "system", PROGRAM)
    validate_program(program)
    if program != sources.read(BOARD, "system", PROGRAM):
        raise ValueError("Charger differs from the S1154 factory input")
    for name in (*SIZES, "battery_fail.png"):
        path = "/system" + IMAGES + name
        data = fs.read("", "system", path)
        if data != sources.read(BOARD, "system", path):
            raise ValueError("Charger resource changed: " + path)
        if name in SIZES and (struct.unpack_from(">II", data, 16) != SIZES[name] or b"tEXtFrames\x006" not in data):
            raise ValueError("Unexpected charger frame geometry")
    abi = imports.inspect(program)
    if abi["unresolved"] or abi["missing_libraries"] or abi["name_only"]:
        raise ValueError("Unverified charger imports: " + str(abi))
    return {"source": BOARD, "split_screen": True, "scales": SIZES, "abi": abi,
            "panel_selection_verified": False, "off_mode_display_verified": False}
