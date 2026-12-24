"""Select one eye-free v74 tracker and preserve the Pro mixed-reality stack."""
from __future__ import annotations

import xml.etree.ElementTree as ET

from vrx_abi import needed, symbols
from vrx_ext4 import attrs
from vrx_sources import PRO, Q2

TRACKER = "/bin/trackingservice"
ENGINE = "/lib64/libtrackingengines.so"
SERVERS = "/lib64/libtrackingserviceservers.so"
RC = "/etc/init/trackingservice.rc"
MANIFEST = "/etc/vintf/manifest/tracking_manifest.xml"
PROFILE = "/system/etc/trackingservice.cfg"
COMPONENTS = (TRACKER, ENGINE, SERVERS)
REMOVED = ("/etc/init/sensorproxy.rc", "/bin/sensorproxy", "/lib64/libfaceeyetrackingledprovider.so",
           "/lib64/libfaceeyetrackingservice.so")
SHARED = ("/lib64/libvrsensors-hidlwrapper.so", "/lib64/vendor.oculus.hardware.sensors@1.0.so",
          "/bin/calibrationserver", "/bin/cameramuxmodeservice")
PRO_MR = ("/bin/mrsystemservice", "/lib64/libmrengine.so")
EYE_ONLY = {"oculus.internal.codecavatar/IAssetReceiver/encoder", "oculus.internal.tracking/IEyeTrackingService/default"}
MR_VENDOR_LIBRARIES = (
    "/lib64/libcvp2.so",
    "/lib64/libcvp2_hfi.so",
    "/lib64/libcvp_common.so",
)
MR_VENDOR_COPY = "/lib64/libhexagon.so"
MR_DSP_FILES = (
    ("/lib/rfsa/adsp/libhexagon_skel.so", "/lib/rfsa/adsp/libhexagon_skel.so"),
    ("/lib/rfsa/adsp/libdfs_skel.so", "/lib/rfsa/adsp/libdfs_skel.so"),
    ("/lib/rfsa/adsp/libboltCvp_skel.so", "/lib/rfsa/adsp/libboltCvp_skel.so"),
    ("/lib/rfsa/adsp/libc++.so.1", "/dsp/cdsp/libc++.so.1"),
    ("/lib/rfsa/adsp/libc++abi.so.1", "/dsp/cdsp/libc++abi.so.1"),
)
MR_MODE_RC = "/etc/init/vrx-quest-mr.rc"
MR_MODE_RC_DATA = (
    b"on property:sys.boot_completed=1\n"
    b"    setprop persist.bolt.unsigned_pd true\n"
    b"    restart mrsystemservice\n"
    b"    stop bootanim\n"
)
SAME_PROCESS_HAL_LABEL = b"u:object_r:same_process_hal_file:s0\0"
MR_VENDOR_CONTEXTS = (
    (rb"/vendor/lib(64)?/libcvp2\.so", b"u:object_r:same_process_hal_file:s0"),
    (rb"/vendor/lib(64)?/libcvp2_hfi\.so", b"u:object_r:same_process_hal_file:s0"),
    (rb"/vendor/lib(64)?/libcvp_common\.so", b"u:object_r:same_process_hal_file:s0"),
    (rb"/vendor/lib(64)?/libhexagon\.so", b"u:object_r:same_process_hal_file:s0"),
    (rb"/vendor/lib/rfsa/adsp/libhexagon_skel\.so", b"u:object_r:same_process_hal_file:s0"),
    (rb"/vendor/lib/rfsa/adsp/libdfs_skel\.so", b"u:object_r:same_process_hal_file:s0"),
    (rb"/vendor/lib/rfsa/adsp/libboltCvp_skel\.so", b"u:object_r:same_process_hal_file:s0"),
    (rb"/vendor/lib/rfsa/adsp/libc\+\+\.so\.1", b"u:object_r:same_process_hal_file:s0"),
    (rb"/vendor/lib/rfsa/adsp/libc\+\+abi\.so\.1", b"u:object_r:same_process_hal_file:s0"),
)
QUEST_PROPERTY_CONTEXTS = {
    b"persist.vendor.ovr.",
    b"persist.vendor.ovr.camera.raw_image_mode",
    b"vendor.ovr.",
}


def endpoints(data: bytes) -> set[str]:
    root = ET.fromstring(data)
    if root.get("type") != "framework":
        raise ValueError("Expected a framework tracking manifest")
    return {h.findtext("name") + "/" + name.text for h in root.findall("hal") for name in h.findall("fqname")}


def selected(sources, config) -> dict[str, bytes]:
    """Keep the tracker, capability registry and RPC servers from one original build."""
    if config["tracking"] != {"client": Q2, "mixed_reality": PRO}:
        raise ValueError("Unknown VRX tracking contract")
    bundle = {path: sources.read(Q2, "system_ext", path) for path in (*COMPONENTS, MANIFEST)}
    bundle[RC] = sources.read(Q2, "system_ext", "/etc/init/trackingservice-net.rc")
    baseline = sources.read(PRO, "system_ext", MANIFEST)
    current = endpoints(bundle[MANIFEST])
    if (endpoints(baseline) != current | EYE_ONLY or current & EYE_ONLY or
            "oculus.internal.tracking/IControllerTrackingService/default" not in current):
        raise ValueError("Review tracker endpoints")
    if bundle[RC].replace(b"group system uhid inet\n", b"group system uhid inet audio\n") != sources.read(
            PRO, "system_ext", RC):
        raise ValueError("Review tracker startup profile")
    dependencies = set(needed(bundle[TRACKER]))
    if (not {ENGINE.split("/")[-1], SERVERS.split("/")[-1]} <= dependencies
            or "libfaceeyetrackingservice.so" in dependencies
            or any("FaceEyeTrackingLedC1" in s for s in symbols(bundle[TRACKER])[0])):
        raise ValueError("Unexpected eye LED or engine dependency")
    for path in SHARED:
        if sources.read(Q2, "system_ext", path) != sources.read(PRO, "system_ext", path):
            raise ValueError("Review shared sensor interface: " + path)
    return bundle


def product_properties(data: bytes) -> bytes:
    """Remove the property that used to launch the retired Pro sensorproxy."""
    line = b"persist.ovr.enable.sensorproxy=true\n"
    lines = data.splitlines(keepends=True)
    if lines.count(line) != 1:
        raise ValueError("Unexpected Pro sensorproxy property")
    lines.remove(line)
    return b"".join(lines)


def install_vendor_runtime(fs, sources) -> dict:
    """Supply the original MR FastRPC host, Hexagon modules and DSP C++ runtime."""
    pro_vendor = sources.volume(PRO, "vendor")
    copy = attrs(pro_vendor.inode_at(MR_VENDOR_COPY))
    if copy[2] >> 12 != 8 or copy[3] != SAME_PROCESS_HAL_LABEL:
        raise ValueError("Unexpected Pro MR DSP bridge metadata")
    fs.write(MR_VENDOR_COPY, sources.read(PRO, "vendor", MR_VENDOR_COPY), copy)

    copied_dsp = []
    for destination, source in MR_DSP_FILES:
        data = sources.read(PRO, "vendor", source)
        metadata = attrs(pro_vendor.inode_at(source))
        if (metadata[2] >> 12 != 8 or data[:5] != b"\x7fELF\x01"
                or int.from_bytes(data[18:20], "little") != 164):
            raise ValueError("Unexpected Pro DSP user module: " + source)
        fs.write(destination, data, (*metadata[:3], SAME_PROCESS_HAL_LABEL))
        copied_dsp.append(destination)

    relabelled = []
    for path in MR_VENDOR_LIBRARIES:
        expected = sources.read(PRO, "vendor", path)
        if fs.original(path) != expected:
            raise ValueError("Board MR library differs from the locked reference: " + path)
        current = attrs(fs.volume.inode_at(path))
        if (current[2] >> 12 != 8 or current[3] != b"u:object_r:vendor_file:s0\0"):
            raise ValueError("Unexpected original MR library label: " + path)
        fs.replace(path, expected, (*current[:3], SAME_PROCESS_HAL_LABEL))
        relabelled.append(path)

    init_metadata = attrs(fs.volume.inode_at("/etc/init/qvrd_vndr.rc"))
    fs.write(MR_MODE_RC, MR_MODE_RC_DATA, init_metadata)

    return {"copied": [MR_VENDOR_COPY, *copied_dsp], "relabelled": relabelled,
            "dsp_mode_service": MR_MODE_RC,
            "file_contexts": [key.decode("ascii") for key, _ in MR_VENDOR_CONTEXTS]}


def extend_vendor_property_contexts(data: bytes, sources) -> bytes:
    """Carry only the Pro vendor property labels needed by the retained services."""
    original = sources.read(PRO, "vendor", "/etc/selinux/vendor_property_contexts")
    selected = [line for line in original.splitlines()
                if line.split() and line.split()[0] in QUEST_PROPERTY_CONTEXTS]
    if ([line.split()[0] for line in selected] !=
            [b"persist.vendor.ovr.", b"persist.vendor.ovr.camera.raw_image_mode", b"vendor.ovr."]):
        raise ValueError("Unexpected Pro Quest property context block")
    existing = {line.split()[0] for line in data.splitlines() if line.split()}
    if existing & QUEST_PROPERTY_CONTEXTS:
        raise ValueError("Conflicting Quest vendor property context")
    return data.rstrip(b"\n") + b"\n" + b"\n".join(selected) + b"\n"


def inspect_vendor_runtime(fs, sources) -> dict:
    """Verify the MR vendor libraries, labels and context rules in the assembled images."""
    volume = fs.volume("", "vendor")
    dsp_sources = dict(MR_DSP_FILES)
    expected = {MR_VENDOR_COPY: MR_VENDOR_COPY, **dsp_sources,
                **{path: path for path in MR_VENDOR_LIBRARIES}}
    for path, source in expected.items():
        if fs.read("", "vendor", path) != sources.read(PRO, "vendor", source):
            raise ValueError("MR vendor library mismatch: " + path)
        metadata = attrs(volume.inode_at(path))
        if metadata[2] >> 12 != 8 or metadata[3] != SAME_PROCESS_HAL_LABEL:
            raise ValueError("MR vendor library label mismatch: " + path)
    if fs.read("", "vendor", MR_MODE_RC) != MR_MODE_RC_DATA:
        raise ValueError("MR unsigned-PD service trigger mismatch")
    contexts = fs.read("", "vendor", "/etc/selinux/vendor_file_contexts")
    fields = {tuple(line.split()[:2]) for line in contexts.splitlines() if line.split()}
    for key, label in MR_VENDOR_CONTEXTS:
        if (key, label) not in fields:
            raise ValueError("Missing MR vendor library context")
    return {"copied": [MR_VENDOR_COPY, *dsp_sources],
            "relabelled": list(MR_VENDOR_LIBRARIES),
            "dsp_mode_service": MR_MODE_RC,
            "file_contexts_verified": True,
            "property_contexts_verified_by_policy": True}


def install(fs, sources, config) -> dict:
    bundle = selected(sources, config)
    if b"FaceEyeTrackingLedProvider14createProvider" not in fs.original("/bin/sensorproxy"):
        raise ValueError("Recheck optional sensor proxy before removal")
    for path in REMOVED:
        fs.remove(path)
    for path, data in bundle.items():
        if path != TRACKER:
            fs.write(path, data)
    import vrx_trackingservice_mag
    tracker_patch = vrx_trackingservice_mag.install(fs, sources)
    import vrx_mr_engine
    mr_engine = vrx_mr_engine.install(fs, sources)
    return {"source": Q2, "files": sorted(bundle), "excluded": list(REMOVED),
            "mr_source": PRO, "mr_engine": mr_engine,
            "tracker_patch": tracker_patch, "device_verified": False}


def inspect(fs, sources, config, imports) -> dict:
    """Validate paths and imports on the assembled image, independently of build receipts."""
    bundle = selected(sources, config)
    for path, data in bundle.items():
        if path == TRACKER:
            continue
        if fs.read("", "system_ext", path) != data:
            raise ValueError("Incomplete tracker set: " + path)
    import vrx_trackingservice_mag
    expected_tracker, tracker_patch = vrx_trackingservice_mag.adapt(bundle[TRACKER])
    if fs.read("", "system_ext", TRACKER) != expected_tracker:
        raise ValueError("Incomplete tracker set: " + TRACKER)
    for path in (PRO_MR[0], *SHARED):
        if fs.read("", "system_ext", path) != sources.read(PRO, "system_ext", path):
            raise ValueError("Changed MR or shared sensor component: " + path)
    import vrx_mr_engine
    mr_engine = vrx_mr_engine.adapt(sources.read(PRO, "system_ext", vrx_mr_engine.MRENGINE))
    if fs.read("", "system_ext", vrx_mr_engine.MRENGINE) != mr_engine[0]:
        raise ValueError("Changed MR or shared sensor component: " + vrx_mr_engine.MRENGINE)
    for path in (*REMOVED, "/etc/init/trackingservice-net.rc"):
        try:
            fs.volume("", "system_ext").inode_at(path)
        except FileNotFoundError:
            continue
        raise ValueError("Conflicting tracker startup or unused backend: " + path)
    if fs.read("", "system", PROFILE) != sources.read(Q2, "system", PROFILE):
        raise ValueError("Mismatched tracking profile")
    results = {}
    for path in (*COMPONENTS, *PRO_MR, *SHARED[2:]):
        row = imports.inspect(fs.read("", "system_ext", path))
        if any(row[key] for key in ("missing_libraries", "name_only", "unresolved")):
            raise ValueError("Incomplete native dependency chain: " + path + " " +
                             str({k: row[k][:3] for k in ("missing_libraries", "name_only", "unresolved")}))
        results[path] = row
    return {"client": Q2, "mixed_reality": PRO, "interfaces": sorted(endpoints(bundle[MANIFEST])),
            "direct_imports": results, "shared_stock_components": list(SHARED),
            "vendor_runtime": inspect_vendor_runtime(fs, sources),
            "mr_engine": mr_engine[1],
            "tracker_patch": tracker_patch,
            "runtime_registration_verified": False, "color_calibration_verified": False,
            "real_14_led_tracking_verified": False}
