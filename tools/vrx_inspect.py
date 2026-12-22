"""Derive hardware contracts from the exact firmware used for assembly."""
from __future__ import annotations

import json
import math
import re
import xml.etree.ElementTree as ET

from vrx_sources import BOARD, PRO, Q2, Q3, Sources, factory


def controller_geometry(data: bytes, target: dict) -> dict:
    """Parse the S1154 OpenCV YAML layout, retaining physical LED order and handedness."""
    text = data.decode("ascii")
    sections = re.split(r"(?m)^(imu\d+):\s*$", text)
    headers = sections[1::2]
    if sorted(headers) != sorted(target["sides"]):
        raise ValueError("Controller list differs from the machine definition")
    rate = int(re.search(r"(?m)^Imu\.fps:\s*(\d+)", sections[0])[1])
    hands = {}
    for name, body in zip(headers, sections[2::2]):
        side = re.search(r'name:\s*"(\w+)"', body)[1]
        count = int(re.search(r"led_num:\s*(\d+)", body)[1])
        if side != target["sides"][name] or count != target["led_count"]:
            raise ValueError(f"Controller calibration mismatch: {name}")
        rows = {}
        for field in ("leds_pos", "leds_normal"):
            values = json.loads(re.search(rf"{field}:\s*(\[[^\]]+\])", body)[1])
            if len(values) != 3 * count or not all(math.isfinite(x) for x in values):
                raise ValueError("Invalid LED vector array")
            rows[field] = [values[i:i+3] for i in range(0, len(values), 3)]
        if any(abs(math.hypot(*v) - 1) > 0.002 for v in rows["leds_normal"]):
            raise ValueError("Invalid LED normal")
        if len(set(map(tuple, rows["leds_pos"]))) != count:
            raise ValueError("Repeated LED position")
        hands[side] = {"imu": name, **rows}
    return {"imu_hz_configured": rate, "hands": hands}


def camera_profile(data: bytes, target: dict) -> dict:
    """Separate physical IDs, declared modes and unresolved runtime timing."""
    fields = dict(re.findall(r"(?m)^([\w-]+)[ \t]*=[ \t]*([^#\r\n]+)", data.decode()))
    streams = {}
    for name, ids in target["cameras"].items():
        prefix = name + "_camera_"
        if list(map(int, fields[prefix + "id"].split(","))) != ids:
            raise ValueError("Unexpected camera group " + name)
        streams[name] = {k: fields[prefix + k].strip() for k in (
            "id", "res", "sensor", "exposure_gain_cfg", "flash_sequence_cfg",
            "rdi_frame_format", "default_frame_format", "stereo_sync_align_mid_exp", "stereo_sync_discrete_aec"
        ) if prefix + k in fields}
    rgb = streams["rgb"]
    if fields["rgb_camera_stereo_merge_frame_force_off"].strip() != "true":
        raise ValueError("Review RGB acquisition layout")
    separate = {}
    for name, camera_id in zip(("rgb-left", "rgb-right"), target["cameras"]["rgb"], strict=True):
        prefix = name + "_camera_"
        mode = {k: fields[prefix + k].strip() for k in (
            "id", "res", "sensor", "rdi_frame_format", "default_frame_format")}
        width, height, *rates = map(int, mode["res"].split())
        if (int(mode["id"]) != camera_id or mode["default_frame_format"] != "yuv420"
                or [2*width, height, *rates] != list(map(int, rgb["res"].split()))):
            raise ValueError("Unexpected independent RGB stream: " + name)
        separate[name] = mode
    sync = {name: int(fields["sync_config_" + name]) for name in ("tracker", "rgb")}
    if set(sync.values()) != {1} or fields.get("sync_config_eye_pose") is not None:
        raise ValueError("Review S1154 frame synchronizer modes")
    return {"streams": streams, "sync_master": fields["tracking_camera_stereo_sync_master"],
            "rgb_channels": separate, "rgb_stereo_merge_forced_off": True, "runtime_plane_layout": None,
            "declared_head_imu_hz": int(fields["sensor_frequency_hz"]),
            "sync_config": sync, "source_event": "get_frame", "eye_pose_event": None,
            "line_pointer_overridden_to_vsync": fields["disp_lineptr_override_to_vsync"] == "true",
            "clock_origin_verified": False,
            "measured_exposures": None, "phase_verified": False}


def display_startup(sources: Sources) -> dict:
    """Collect original init declarations, keeping process restart and timing distinct."""
    entries = {}
    for source, partition, path in (
            (BOARD, "vendor", "/etc/init/vendor.qti.hardware.display.composer-service.rc"),
            (BOARD, "vendor", "/etc/init/vendor.qti.hardware.display.allocator-service.rc"),
            (PRO, "system", "/system/etc/init/surfaceflinger.rc")):
        text = sources.read(source, partition, path).decode()
        rows = [line.split() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
        service, = [row for row in rows if row[0] == "service"]
        entries[service[1]] = {"source": source + "/" + partition + path, "binary": service[2],
                               "init_rules": [" ".join(row) for row in rows if row[0] in (
                                   "class", "writepid", "task_profiles", "onrestart", "disabled")]}
    from vrx_display import FLINGER, period_sources
    period = period_sources(sources.read(PRO, "system", FLINGER),
                            sources.read(PRO, "system", "/system/lib64/android.hardware.graphics.composer@2.4.so"))
    return {"original_services": entries, "period_selection": period,
            "physical_scan_verified": False, "present_fences_measured": False}


def tracking_modes(sources: Sources, system: str) -> dict:
    """Measure the original declaration of frame purpose and exposure per mode."""
    profile = json.loads(sources.read(system, "odm", "/etc/cameramuxmode/configv2.json"))
    prop = sources.read(system, "odm", "/etc/build.prop").decode()
    controller = re.search(r"(?m)^ro\.device\.feature\.tracking\.default_controller_type=(\w+)", prop)[1]
    modes = {}
    for mode in profile["cameraSystems"]["worldTracking"]["modes"]:
        uses = {r["name"]: r["slots"] for r in mode["purposes"] + mode["controlPurposes"]}
        modes[mode["name"]] = {
            "environment": uses.get("iot", []), "ring": uses.get("constellation", []),
            "ambient": uses.get("ambient_controller", []),
            "exposure": uses.get("constellationExposureControl", []),
            "led": mode.get("capabilities", {}).get("constellation_led", {}).get("slots", [])
        }
    return {"controller": controller, "modes": modes}


def manifest_entries(sources: Sources, system: str, partition: str) -> set:
    """Read both main manifest and fragments, retaining exact versions and instances."""
    folder = ("/system" if partition == "system" else "") + "/etc/vintf/manifest"
    volume = sources.volume(system, partition)
    xml = [folder + ".xml"]
    for entry, _ in volume.inode_at(folder).opendir():
        name = entry.name_bytes.decode()
        if name.endswith(".xml"):
            xml.append(folder + "/" + name)
    result = set()
    for path in sorted(xml):
        root = ET.fromstring(sources.read(system, partition, path))
        for hal in root.findall("hal"):
            name = hal.findtext("name")
            for fq in hal.findall("fqname"):
                if fq.text:
                    result.add(name + fq.text)
            for interface in hal.findall("interface"):
                for version in hal.findall("version"):
                    for instance in interface.findall("instance"):
                        result.add(f"{name}@{version.text}::{interface.findtext('name')}/{instance.text}")
    return result


def compare_requirements(data: bytes, entries: set) -> list:
    """Report exact declarations only. Version ranges and runtime checks require libvintf."""
    rows = []
    for hal in ET.fromstring(data).findall("hal"):
        if hal.get("optional") == "true":
            continue
        name = hal.findtext("name")
        versions = [v.text for v in hal.findall("version")]
        candidates = sorted(k for k in entries if k.startswith(name + "@"))
        for interface in hal.findall("interface"):
            for instance in interface.findall("instance"):
                suffix = f"::{interface.findtext('name')}/{instance.text}"
                rows.append({"name": name, "interface": suffix, "versions": versions,
                             "declared": candidates,
                             "exact": any(name + "@" + v + suffix in entries for v in versions)})
    return rows


def imu_selection(sources: Sources) -> dict:
    """Replay the common v74 selector without starting acquisition."""
    import struct

    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X19

    path = "/lib64/libvrsensors-hidlwrapper.so"
    wrapper = sources.read(Q2, "system_ext", path)
    if wrapper != sources.read(PRO, "system_ext", path):
        raise ValueError("IMU transport differs between tracking and MR builds")
    key = b"persist.vendor.ovr.imu.direct_channel"
    if (not wrapper.startswith(b"oculus.sensor.hmd_imu.\0", 0x408af)
            or not wrapper.startswith(b"direct_channel_default\0", 0x42724)
            or not wrapper.startswith(key + b"\0", 0x3ead2)
            or struct.unpack_from("<I", wrapper, 0xab64c)[0] != 0x94002f21):
        raise ValueError("Unexpected v74 IMU selector")
    # At 0xab63c w19 holds the metadata result. Stop at the branch to
    # property_get_bool, inject only the property return, then stop before logging.
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0xab000, 4096)
    cpu.mem_write(0xab000, wrapper[0xab000:0xac000])
    decisions = []
    for metadata in (0, 1):
        for prop in (0, 1):
            cpu.reg_write(UC_ARM64_REG_X19, metadata)
            cpu.emu_start(0xab63c, 0xab658, count=4)
            queried = cpu.reg_read(UC_ARM64_REG_PC) == 0xab64c
            if queried:
                if cpu.reg_read(UC_ARM64_REG_X0) != 0x3ead2 or cpu.reg_read(UC_ARM64_REG_X1):
                    raise ValueError("Unexpected IMU property or default")
                cpu.reg_write(UC_ARM64_REG_X0, prop)
                cpu.emu_start(0xab650, 0xab658, count=2)
            path = {0xab658: "direct", 0xab6ac: "fmq"}[cpu.reg_read(UC_ARM64_REG_PC)]
            if queried == bool(metadata) or path != ("direct" if metadata or prop else "fmq"):
                raise ValueError("Unknown IMU transport branch")
            decisions.append({"direct_channel_default": bool(metadata), "property": bool(prop),
                              "property_read": queried, "selected": path})
    return {"key": key.decode(), "sensor_prefix": "oculus.sensor.hmd_imu.", "decisions": decisions,
            "runtime_metadata_verified": False, "retained_property_verified": False,
            "imu_stream_verified": False}


def sensor_registry(sources: Sources, trinity: bytes) -> dict:
    """Separate chip mounting, SSC factory correction and QVR display orientation."""
    from ext4 import Volume

    profile = "/etc/sensors/config/sxr2130_trinity_icm4x6xx_0.json"
    document = json.loads(sources.read(BOARD, "vendor", profile), object_pairs_hook=factory.unique_fields)
    for key, value in (("soc_id", "356"), ("platform_subtype_id", "1"), ("platform_version", "65536")):
        if document["config"][key] != [value]:
            raise ValueError("Inconsistent IMU board selection")
    prefix = "icm4x6xx_0_platform"
    axes = {"x": "+y", "y": "+x", "z": "-z"}
    defaults = {"orient": axes, "temp.fac_cal.bias": {"x": 0}, "temp.fac_cal.scale": {"x": 1}}
    for channel in ("gyro", "accel"):
        defaults[channel + ".fac_cal.bias"] = dict.fromkeys("xyz", 0)
        defaults[channel + ".fac_cal.corr_mat"] = {
            f"{i}_{j}": int(i == j) for i in range(3) for j in range(3)}
    with sources.source(factory.PERSIST).open("rb") as stream:
        volume = Volume(stream)
        for suffix, expected in defaults.items():
            name = prefix + "." + suffix
            board = document[prefix]
            for part in suffix.split("."):
                board = board["." + part]
            with volume.inode_at("/sensors/registry/registry/" + name).open() as file:
                state = json.loads(file.read().rstrip(b"\0"), object_pairs_hook=factory.unique_fields)[name]
            convert = str if suffix == "orient" else float
            for source in (board, state):
                if {key: convert(item["data"]) for key, item in source.items() if key != "owner"} != expected:
                    raise ValueError("Review sensor calibration before applying VIO corrections: " + suffix)
    if re.findall(rb"(?m)^sensor_orientation\s*=\s*([^\r\n]+)", trinity) != [b"2 -1 3"]:
        raise ValueError("Review QVR axis convention")
    return {"board_profile": profile, "mount": axes, "qvr_orientation": [2, -1, 3],
            "matching_registry_records": len(defaults), "factory_corrections_identity": True,
            "live_dsp_correction_verified": False, "published_axes_verified": False}


def inspect_board(sources: Sources, config: dict) -> dict:
    """Produce a static hardware report without contacting either headset."""
    from vrx_board_tree import receiver_wiring
    from vrx_constellation import probe
    def vendor(path: str) -> bytes:
        return sources.read(BOARD, "vendor", path)

    from vrx_calibration import read_rig

    trinity = vendor("/etc/qvr/cfg/356/1/65536/trinity.txt")
    cameras = camera_profile(trinity, config)
    _, calibration = read_rig(sources, cameras)
    geometry = controller_geometry(vendor("/etc/qvr/ivctrl.yaml"), config["controller"])
    modes = {item: tracking_modes(sources, item) for item in (Q2, Q3, PRO)}
    for name in ("default", "handsAndControllers"):
        slots = modes[Q2]["modes"][name]
        if not slots["ring"] or not slots["ring"] == slots["exposure"] == slots["led"]:
            raise ValueError("Inconsistent Quest 2 ring timing contract")
    decoders = {model: probe(sources, model, geometry) for model in (Q2, PRO)}
    for side in geometry["hands"]:
        if decoders[Q2]["stock_cad"][side]["profile_sha256"] != decoders[PRO]["stock_cad"][side]["profile_sha256"]:
            raise ValueError("Controller CAD profiles differ between reference builds")
    radio = {}
    for path in ("hw/init.target.rc", "nordic.rc", "vendor.kineticsxr.hardware.nordic@1.0-service.rc",
                 "vendor.shadowcreator.hardware.nordic@1.0-service.rc"):
        lines = vendor("/etc/init/" + path).decode().splitlines()
        radio[path] = [s.strip() for s in lines if not s.lstrip().startswith("#") and
                       ("jsrequest" in s or "jsmem" in s or s.startswith("service "))]
    sensors = sources.read(PRO, "odm", "/etc/init/vendor.oculus.hardware.sensors@1.0-service.rc").decode()
    startup = sources.read(PRO, "vendor", "/etc/init/hw/init.kona.rc").decode()
    matrix = sources.read(PRO, "system", "/system/etc/vintf/compatibility_matrix.device.xml")
    device = manifest_entries(sources, BOARD, "vendor")
    framework = manifest_entries(sources, PRO, "system")
    with sources.source(factory.SUPER).open("rb") as stream:
        layout = factory.raw.read_layout(stream, 1, sources.pins[factory.SUPER]["bytes"])
    return {
        "target": config, "device_access": False, "flash_ready": False, "factory_super_slot_1": layout,
        "radio": {"stock_declarations": radio, "wiring": receiver_wiring(sources),
                  "active_spi": None, "led_control_verified": False},
        "geometry": geometry, "cameras": cameras, "calibration": calibration, "original_modes": modes,
        "display_startup": display_startup(sources), "imu_selection": imu_selection(sources),
        "imu_registry": sensor_registry(sources, trinity),
        "stock_led_decoder": decoders,
        "sensor_interfaces": re.findall(r"(?m)^\s*interface (.+)$", sensors),
        "original_restart_targets": re.findall(r"(?m)^\s*onrestart restart (.+)$", sensors),
        "syncboss_wait": [x.strip() for x in startup.splitlines() if "fw_update_complete" in x],
        "declaration_comparison": {
            "scope": "device-specific framework matrix vs vendor and device matrix vs system only",
            "framework_needs": compare_requirements(matrix, device),
            "device_needs": compare_requirements(vendor("/etc/vintf/compatibility_matrix.xml"), framework),
            "full_vintf_verified": False,
        }
    }
