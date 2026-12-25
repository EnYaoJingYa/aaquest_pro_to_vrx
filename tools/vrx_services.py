"""Trace the Pro sensor clients to concrete declarations in the assembled VRX images."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from vrx_abi import needed, symbols
from vrx_sources import BOARD, PRO, Q2, Q3
from vrx_tracking import endpoints
from vrx_vintf import declarations, manifests

SENSORS = "vendor.oculus.hardware.sensors"
WRAPPER = "libvrsensors-hidlwrapper.so"
CLIENTS = ("trackingservice", "calibrationserver", "mrsystemservice", "cameramuxmodeservice")
BOARD_RC = ("vrx-imu", "vrx-controller", "qvrd_vndr", "vendor.shadowcreator.hardware.nordic@1.0-service",
            "android.hardware.camera.provider@2.4-service_64", "android.hardware.sensors@2.0-service-multihal")
# A reference to a factory or constructor does not establish that a service got called.
FACTORIES = {
    "ICameraProvider": ("createCameraProvider", "createLegacyCameraProvider"),
    "IImu": ("createImuSensor", "createImuDirectSensor", "createImuFmqSensor", "createLegacyImuSensor"),
    "IControllerProvider": ("ControllerProviderC1Ev", "createControllerProvider"),
    "IFaceEyeTrackingLed": ("FaceEyeTrackingLedC1Ev", "createFaceEyeTrackingLed"),
    "IMag": ("createMagSensor", "createLegacyMagSensor"),
    "IZapper": ("createZapStream",),
    "IIad": ("createIadSensor", "createLegacyIadSensor"),
    "IExternalTimingProvider": ("createExternalTimingProvider",),
}


def bindings(imports):
    """Only undefined HIDL getter symbols count as references to the default service API."""
    pattern = r"^_ZN6vendor6oculus8hardware\d+(sensors(?:_java)?)4V1_0\d+(I[A-Za-z]+)\d+((?:tryG|g)etService)E"
    for symbol in sorted(imports):
        if match := re.match(pattern, symbol):
            yield match[2], match[3]


def service_stanzas(fs, part: str, stems) -> dict:
    """Read named init stanzas. Do not infer successful startup from an RC file."""
    rows = {}
    for stem in stems:
        path = "/etc/init/" + stem + ".rc"
        data = fs.read("", part, path).decode()
        current = None
        for line in data.splitlines():
            words = line.split("#", 1)[0].split()
            if not words:
                continue
            if words[0] in ("on", "import"):
                current = None
            if words[0] == "service":
                name, binary = words[1:3]
                if name in rows or not binary.startswith("/" + part + "/"):
                    raise ValueError("Conflicting service: " + name)
                fs.volume("", part).inode_at(binary.removeprefix("/" + part))
                current = {"rc": "/" + part + path, "program": binary, "args": words[3:],
                           "interfaces": [], "disabled": False, "onrestart": []}
                rows[name] = current
            elif current is not None:
                if words[0] in ("class", "user", "task_profiles", "group"):
                    current[words[0]] = words[1:]
                elif words[0] in ("disabled", "oneshot"):
                    current[words[0]] = True
                elif words[0] == "interface":
                    current["interfaces"].append(" ".join(words[1:]))
                elif words[0] == "onrestart":
                    current["onrestart"].append(" ".join(words[1:]))
    return rows


def tracking_comparison(fs, sources, imports) -> dict:
    """Compare three stock clients with the one installed for this board."""
    binary = "/bin/trackingservice"
    wrapper = "/lib64/" + WRAPPER
    manifest = "/etc/vintf/manifest/tracking_manifest.xml"
    installed = fs.read("", "system_ext", binary)
    shared = fs.read("", "system_ext", wrapper)
    pro = sources.read(PRO, "system_ext", binary)
    main_symbols = symbols(pro)[0]
    main_libs = set(needed(pro))
    from vrx_trackingservice import adapt as adapt_tracker
    installed_q2, _tracker_details = adapt_tracker(
        sources.read(Q2, "system_ext", binary)
    )

    active = endpoints(fs.read("", "system_ext", manifest))
    report = {}
    for model, rc in ((PRO, "trackingservice"), (Q2, "trackingservice-net"), (Q3, "trackingservice")):
        component = sources.read(model, "system_ext", binary)
        ref = endpoints(sources.read(model, "system_ext", manifest))
        symbols_required = symbols(component)[0]
        libs = set(needed(component))
        startup = sources.read(model, "system_ext", "/etc/init/" + rc + ".rc").decode()
        if startup.count("service trackingservice /system_ext/bin/trackingservice") != 1:
            raise ValueError("Unexpected stock tracking service")
        direct = imports.inspect(component)
        report[model] = {
            "installed_binary": (installed_q2 if model == Q2 else component) == installed,
            "installed_via_reviewed_patch": model == Q2,
            "same_wrapper": sources.read(model, "system_ext", wrapper) == shared,
            "references_face_service": "libfaceeyetrackingservice.so" in libs,
            "references_eye_led_constructor": any("FaceEyeTrackingLedC1Ev" in s for s in symbols_required),
            "references_rgb_online_calibration_check": any("isRgbOCalEnabled" in s for s in symbols_required),
            "startup_requires_vision": bool(re.search(r"(?m)^\s*(?!#)\w+ .*?/vision\b", startup)),
            "startup_groups": re.findall(r"(?m)^\s*group (.+)$", startup),
            "reference_manifest_only": sorted(ref - active),
            "installed_manifest_only": sorted(active - ref),
            "additional_libraries_vs_pro": sorted(libs - main_libs),
            "additional_symbols_vs_pro": sorted(symbols_required - main_symbols),
            "direct_imports_against_vrx": direct,
        }
    if [k for k, row in report.items() if row["installed_binary"]] != [Q2]:
        raise ValueError("Ambiguous tracking service owner")
    return report


QVR_RC = "/etc/init/qvrd_vndr.rc"
QVR_TEST = "/bin/qvrservicetest"


def acquisition_rc(sources) -> bytes:
    """Leave S1154 hardware initialization intact, with no competing boot test client."""
    rc = sources.read(BOARD, "vendor", QVR_RC)
    tool = sources.read(BOARD, "vendor", QVR_TEST)
    if (b" -t tracking_mode([3], 4, 6)\0" not in tool or b" -d duration([30] sec)\0" not in tool
            or b"service qvrd_vndr /vendor/bin/hw/qvrservice\n" not in rc):
        raise ValueError("S1154 QVR client or service changed")
    client = (b"service qvr_test /vendor/bin/qvrservicetest -t 6 -d 1\n"
              b"    class late_start\n    user system\n    group system\n    oneshot\n\n")
    if rc.count(client) != 1:
        raise ValueError("Unexpected QVR boot client")
    return rc.replace(client, b"")


def inspect_acquisition(fs, sources, board) -> dict:
    """Check the actual version gate in the S1154 service, separate from hardware acquisition."""
    import struct

    service = fs.read("", "vendor", "/bin/hw/qvrservice")
    release, = re.findall(rb"(?m)^ro\.build\.version\.release=(\d+)$", fs.read("", "system", "/system/build.prop"))
    # property_get(ro.build.version.release) -> atoi -> cmp #11 -> b.gt GetInstance
    offsets = (0x11ac, 0x11c8, 0x11d0, 0x11d4, 0x11d8, 0x1298)
    ops = tuple(struct.unpack_from("<I", service, offset)[0] for offset in offsets)
    if (service != sources.read(BOARD, "vendor", "/bin/hw/qvrservice")
            or not service.startswith(b"ro.build.version.release\0", 0xab3)
            or ops != (0x912acc00, 0x940003de, 0x940003e0, 0x71002c1f, 0x5400060c, 0x940003ba)
            or int(release) <= 11):
        raise ValueError("QVR service initialization branch changed")
    if ("qvr_test" in board or board["qvrd_vndr"]["program"] != "/vendor/bin/hw/qvrservice"
            or fs.read("", "vendor", QVR_RC) != acquisition_rc(sources)
            or fs.read("", "vendor", QVR_TEST) != sources.read(BOARD, "vendor", QVR_TEST)):
        raise ValueError("Unexpected QVR acquisition or test service")
    return {"android_release": int(release), "after_lock": "QVRService::GetInstance",
            "removed_boot_request": {"client": QVR_TEST, "tracking_mode": 6, "duration_s": 1},
            "hardware_open_verified": False, "effective_exposure_owner_verified": False}


def inspect_wear(fs, sources, framework, interfaces) -> dict:
    """Require the single board declaration, init service and labels to agree."""
    from vrx_wear import LABEL, MANIFEST, NAME, PACKAGE, SOURCE, attrs

    api = interfaces["IPowerstate"]
    endpoint = PACKAGE + "@1.0::IPowerstate default"
    row = framework[NAME]
    offers = [name for name, entry in framework.items() if endpoint in entry["interfaces"]]
    device = [m for p in ("vendor", "odm") for m in manifests(fs, p)]
    providers = [h for m in device for h in m.findall("hal") if h.findtext("name") == PACKAGE]
    if (api["board_declarations"] != ["1.0"] or "trackingservice" not in api["consumer_references"]
            or offers != [NAME] or len(providers) != 1 or row["interfaces"] != [endpoint]
            or row["program"] != "/system_ext/bin/" + NAME or not row.get("oneshot")
            or row["disabled"] or row["onrestart"] or row["user"] != ["system"]
            or fs.read("", "vendor", MANIFEST) != sources.read(PRO, "odm", MANIFEST)):
        raise ValueError("Wear sensor service binding mismatch")
    inode = fs.volume("", "system_ext").inode_at("/bin/" + NAME)
    if attrs(inode) != (0, 2000, 0o100755, LABEL + b"\0"):
        raise ValueError("Invalid wear sensor executable metadata")
    base = "/etc/selinux/system_ext_"
    for kind, key, expected in (
        ("file", row["program"], LABEL.decode()),
        ("hwservice", PACKAGE + "::IPowerstate", "u:object_r:vrx_wear_hwservice:s0"),
    ):
        lines = fs.read("", "system_ext", base + kind + "_contexts").decode().splitlines()
        if [line.split() for line in lines if line.split()[:1] == [key]] != [[key, expected]]:
            raise ValueError("Wrong wear context for " + key)
    from vrx_camera import SOURCE as CAMERA_SOURCE
    from vrx_iad import CIL_SOURCE as IAD_SOURCE
    if not fs.read("", "system_ext", base + "sepolicy.cil").endswith(
            (SOURCE / "vrx_wear.cil").read_bytes() +
            (CAMERA_SOURCE / "vrx_camera.cil").read_bytes() +
            IAD_SOURCE.read_bytes()):
        raise ValueError("Wear policy missing or changed")
    sensor = "sxr2130_trinity_rpr0521rs_0.json"
    if (b'".proximity"' not in fs.read("", "vendor", "/etc/sensors/config/" + sensor)
            or not any(f.get("name") == "android.hardware.sensor.proximity" for f in ET.fromstring(
                fs.read("", "vendor", "/etc/permissions/android.hardware.sensor.proximity.xml")).findall("feature"))):
        raise ValueError("Board proximity configuration missing")
    return {"provider": NAME, "binding": endpoint, "board_profile": sensor, "wake_up_sensor_verified": False,
            "events_verified": False, "service_registration_verified": False}


def inspect_iad(fs, sources, config, framework, interfaces) -> dict:
    """Validate the fixed VRX IAD provider and its reviewer-visible patch."""
    import vrx_iad

    row = framework[vrx_iad.NAME]
    endpoint = vrx_iad.PACKAGE + "@1.0::IIad default"
    api = interfaces["IIad"]
    if (row["interfaces"] != [endpoint] or row["program"] != "/system_ext" + vrx_iad.PROGRAM
            or row["class"] != ["hal"] or row["user"] != ["system"]
            or row.get("group") != ["system"] or row["args"] or row["disabled"]
            or not row.get("oneshot") or row["onrestart"]
            or api["board_declarations"] != ["1.0"]
            or api["consumer_references"] != ["trackingservice"]):
        raise ValueError("Fixed IAD service binding mismatch")
    details = vrx_iad.inspect(fs, sources, config)
    base = "/etc/selinux/system_ext_"
    for kind, key, label in (
        ("file", "/system_ext/bin/vrx-iad", vrx_iad.EXEC_LABEL.decode()),
        ("file", "/system_ext/lib64/libiad.so", vrx_iad.LIB_LABEL.decode()),
        ("hwservice", vrx_iad.ENDPOINT, "u:object_r:vrx_iad_hwservice:s0"),
    ):
        lines = fs.read("", "system_ext", base + kind + "_contexts").decode().splitlines()
        if [line.split() for line in lines if line.split()[:1] == [key]] != [[key, label]]:
            raise ValueError("Wrong IAD context for " + key)
    return details


SENSOR_MANIFEST = "/etc/vintf/manifest/vrx-sensors.xml"


def sensor_manifest(sources) -> bytes:
    """Keep one v1.0 HAL declaration across separate board processes."""
    from vrx_service_registry import sensor_manifest_apis

    root = ET.fromstring(sources.read(PRO, "odm", "/etc/vintf/manifest/" + SENSORS + "@1.0-service.xml"))
    hal, = root.findall("hal")
    expected = sensor_manifest_apis()
    for interface in hal.findall("interface"):
        if interface.findtext("name") not in expected:
            hal.remove(interface)
    names = [i.findtext("name") for i in hal.findall("interface")]
    if (hal.findtext("name") != SENSORS or hal.findtext("transport") != "hwbinder"
            or hal.findtext("version") != "1.0" or sorted(names) != sorted(expected) or hal.findall("fqname")
            or any([n.text for n in i.findall("instance")] != ["default"] for i in hal.findall("interface"))):
        raise ValueError("Review Pro sensor manifest")
    ET.indent(root)
    return ET.tostring(root) + b"\n"


def inspect_imu(fs, sources, config, board, interfaces) -> dict:
    """Check the installed producer, consumer declarations and device-specific data together."""
    from vrx_head_imu import (CONTEXTS, LIB, NAME, PACKAGE, PROFILE, PROGRAM, RC, SOURCE,
                              attrs, calibration)

    def read(path):
        return fs.read("", "vendor", path)

    endpoint = PACKAGE + "@1.0::IImu default"
    api = interfaces["IImu"]
    row = board[NAME]
    providers = [h for p in ("vendor", "odm") for root in manifests(fs, p) for h in root.findall("hal")
                 if h.findtext("name") == PACKAGE and (h.findall("interface[name='IImu']") or
                 any("::IImu/" in (q.text or "") for q in h.findall("fqname")))]
    if (api["board_declarations"] != ["1.0"] or len(providers) != 1
            or set(api["consumer_references"]) != {"trackingservice", "calibrationserver"}
            or [s for s, entry in board.items() if endpoint in entry["interfaces"]] != [NAME]
            or row["interfaces"] != [endpoint] or row["program"] != "/vendor" + PROGRAM
            or row["user"] != ["system"] or row["class"] != ["hal"] or row["args"]
            or row["disabled"] or row["onrestart"] or not row.get("oneshot")
            or read(RC) != (SOURCE / "vrx-imu.rc").read_bytes() or read(SENSOR_MANIFEST) != sensor_manifest(sources)
            or read(LIB) != sources.read(PRO, "odm", LIB) or read(PROFILE) != calibration(sources, config)):
        raise ValueError("IMU service binding or factory profile mismatch")
    volume = fs.volume("", "vendor")
    for path, group, mode, label in ((PROGRAM, 2000, 0o100755, b"vrx_imu_exec"),
                                      (PROFILE, 1000, 0o100440, b"vrx_imu_profile")):
        if attrs(volume.inode_at(path)) != (0, group, mode, b"u:object_r:" + label + b":s0\0"):
            raise ValueError("Invalid IMU metadata for " + path)
    base = "/etc/selinux/vendor_"
    for kind, rules in CONTEXTS.items():
        lines = read(base + kind + "_contexts").splitlines()
        for key, label in rules:
            if [line.split() for line in lines if line.split()[:1] == [key]] != [[key, b"u:object_r:" + label + b":s0"]]:
                raise ValueError("Invalid IMU service context")
    imu_rules = (SOURCE / "vrx_imu.cil").read_bytes()
    if read(base + "sepolicy.cil").count(imu_rules) != 1:
        raise ValueError("IMU policy missing or changed")
    return {"provider": NAME, "binding": endpoint, "profile_matches_factory_recipe": True,
            "service_registration_verified": False, "physical_rates_verified": False,
            "axis_convention_verified_on_device": False, "sensor_data_verified": False}


def sensor_consumers(fs, sources, config) -> dict:
    """Distinguish Pro RC, original manifest, ELF imports and actual VRX-side offers."""
    from vrx_sensor_start import missing_service

    board = service_stanzas(fs, "vendor", BOARD_RC)
    framework = service_stanzas(fs, "system_ext",
                                CLIENTS + ("vrx-wear", "vrx-camera", "vrx-iad"))
    if board.keys() & framework.keys():
        raise ValueError("Overlapping sensor services")
    wrapper_path = "/lib64/" + WRAPPER
    installed = fs.read("", "system_ext", wrapper_path)
    from vrx_trackingservice import adapt as adapt_tracker
    original_tracker = sources.read(Q2, "system_ext", "/bin/trackingservice")
    expected_tracker, _tracker_details = adapt_tracker(original_tracker)
    if (installed != sources.read(PRO, "system_ext", wrapper_path) or
            fs.read("", "system_ext", "/bin/trackingservice") != expected_tracker):
        raise ValueError("Repeat the null service analysis on the selected tracker")
    failure = missing_service(sources)
    failure["selected_tracker"] = Q2
    wrapper, exports = symbols(installed)
    getters = dict(bindings(wrapper))
    clients = {}
    for name in CLIENTS:
        path = "/bin/" + name
        program = fs.read("", "system_ext", path)
        imports, _ = symbols(program)
        if WRAPPER not in needed(program):
            raise ValueError("Sensor wrapper path changed: " + name)
        delegated = sorted(imports & exports)
        factories = {api: [s for s in delegated if any(t in s for t in names)]
                     for api, names in FACTORIES.items()}
        clients[name] = {"direct_getters": dict(bindings(imports)),
                         "wrapper_imports": {k: v for k, v in factories.items() if v}}
    pro_rc = sources.read(PRO, "odm", "/etc/init/" + SENSORS + "@1.0-service.rc").decode()
    pro_services = set(re.findall(r"(?m)^\s*interface (\S+) (\S+)$", pro_rc))
    fragments = [ET.fromstring(sources.read(PRO, "odm", "/etc/vintf/manifest/" + package + "@1.0-service.xml"))
                 for package in (SENSORS, SENSORS + "_java")]
    original = declarations(fragments, 5)
    offered = declarations([m for p in ("vendor", "odm") for m in manifests(fs, p)], 5)
    interfaces = {}
    for key, versions in sorted(original.items()):
        fmt, package, endpoint = key
        api, instance = endpoint.split("/")
        if versions != {"1.0"} or fmt != "hidl" or api in interfaces:
            raise ValueError("Unexpected reference sensor API: " + api)
        callers = [name for name, links in clients.items()
                   if api in links["direct_getters"] or api in links["wrapper_imports"]]
        interfaces[api] = {
            "reference": package + "@1.0::" + endpoint,
            "reference_rc": (package + "@1.0::" + api, instance) in pro_services,
            "wrapper_getter": getters.get(api), "consumer_references": callers,
            "board_declarations": sorted(offered.get(key, ())),
            "exclude_hardware": api == "IFaceEyeTrackingLed",
        }
    if (interfaces["IFaceEyeTrackingLed"]["consumer_references"]
            or interfaces["IFaceEyeTrackingLed"]["board_declarations"]
            or "FaceEyeTrackingLedC1" in failure["tracking_calls"][Q2]
            or "ControllerProviderC1" not in failure["tracking_calls"][Q2]):
        raise ValueError("Unexpected hardware dependencies in VRX tracking")
    failure["undeclared_constructor_risks"] = [
        api for api, item in failure["branches"].items() if item["on_null"] == "terminate"
        and interfaces[api]["consumer_references"] and not interfaces[api]["board_declarations"]]
    from vrx_service_registry import inspect as inspect_registry
    registry = inspect_registry(fs, sources, config, board, framework, interfaces)
    from vrx_devicecert import inspect as inspect_devicecert
    devicecert = inspect_devicecert(fs, sources)
    return {"stanzas": {**board, **framework}, "clients": clients, "interfaces": interfaces,
            "null_service_probe": failure,
            "wear": inspect_wear(fs, sources, framework, interfaces),
            "iad": inspect_iad(fs, sources, config, framework, interfaces),
            "imu": inspect_imu(fs, sources, config, board, interfaces),
            "devicecert": devicecert,
            "acquisition": inspect_acquisition(fs, sources, board),
            "service_registry": registry,
            "other_wrapper_getters": {k: v for k, v in getters.items() if k not in interfaces},
            "scope": "selected native init files and direct ELF imports, not actual call paths",
            "service_registration_verified": False, "device_data_verified": False}
