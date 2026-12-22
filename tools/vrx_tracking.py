"""Select one eye-free v74 tracker and preserve the Pro mixed-reality stack."""
from __future__ import annotations

import xml.etree.ElementTree as ET

from vrx_abi import needed, symbols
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


def install(fs, sources, config) -> dict:
    bundle = selected(sources, config)
    if b"FaceEyeTrackingLedProvider14createProvider" not in fs.original("/bin/sensorproxy"):
        raise ValueError("Recheck optional sensor proxy before removal")
    for path in REMOVED:
        fs.remove(path)
    for path, data in bundle.items():
        fs.write(path, data)
    return {"source": Q2, "files": sorted(bundle), "excluded": list(REMOVED),
            "mr_source": PRO, "device_verified": False}


def inspect(fs, sources, config, imports) -> dict:
    """Validate paths and imports on the assembled image, independently of build receipts."""
    bundle = selected(sources, config)
    for path, data in bundle.items():
        if fs.read("", "system_ext", path) != data:
            raise ValueError("Incomplete tracker set: " + path)
    for path in (*PRO_MR, *SHARED):
        if fs.read("", "system_ext", path) != sources.read(PRO, "system_ext", path):
            raise ValueError("Changed MR or shared sensor component: " + path)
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
            "runtime_registration_verified": False, "color_calibration_verified": False,
            "real_14_led_tracking_verified": False}
