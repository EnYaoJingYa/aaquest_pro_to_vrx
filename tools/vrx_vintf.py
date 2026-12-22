"""Board-specific VINTF assembly and bidirectional declaration checks for the VRX."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from vrx_sources import BOARD

ROOT = "/etc/vintf/"
PRO_COMPOSER = ROOT + "manifest/vendor.oculus.hardware.composer-service.xml"
COMPOSER = "android.hardware.graphics.composer"


def select_board(fs, sources) -> None:
    """Retire the unused Strata instance and declare the installed board VNDK."""
    root = ET.fromstring(fs.original(PRO_COMPOSER))
    hal, = root.findall("hal")
    if (root.get("type"), hal.get("override"), hal.findtext("name"), hal.findtext("version"),
            hal.findtext("interface/name"), hal.findtext("interface/instance")) != (
            "framework", "true", COMPOSER, "2.4", "IComposer", "display"):
        raise ValueError("Unexpected Pro display manifest")
    board = sources.read(BOARD, "vendor", ROOT + "manifest/vendor.qti.hardware.display.composer-service.xml")
    if not any(h.findtext("name") == COMPOSER and h.findtext("version") == "2.3"
               and h.findtext("interface/name") == "IComposer" and h.findtext("interface/instance") == "default"
               for h in ET.fromstring(board).findall("hal")):
        raise ValueError("Board composer missing")
    fs.remove(PRO_COMPOSER)

    manifest = ROOT + "manifest.xml"
    current = fs.original(manifest)
    stock = sources.read(BOARD, "system_ext", manifest)
    required = ET.fromstring(sources.read(BOARD, "vendor", ROOT + "compatibility_matrix.xml"))
    if ([n.text for n in required.findall("vendor-ndk/version")] != ["30"]
            or [n.text for n in ET.fromstring(current).findall("vendor-ndk/version")] != ["32"]):
        raise ValueError("Unexpected VNDK declaration")
    element, = re.findall(rb"    <vendor-ndk>\s*<version>30</version>\s*</vendor-ndk>\n", stock)
    if current.count(b"</manifest>") != 1:
        raise ValueError("Missing framework manifest end")
    fs.write(manifest, current.replace(b"</manifest>", element + b"</manifest>"))


def manifests(fs, part: str):
    """Walk the main manifest and any fragments. Product can provide fragments alone."""
    folder = ("/system" if part == "system" else "") + ROOT + "manifest"
    try:
        yield ET.fromstring(fs.read("", part, folder + ".xml"))
    except FileNotFoundError:
        if part not in {"product", "odm"}:
            raise
    try:
        directory = fs.volume("", part).inode_at(folder)
    except FileNotFoundError:
        return
    for entry, _ in directory.opendir():
        name = entry.name_bytes.decode()
        if name.endswith(".xml"):
            yield ET.fromstring(fs.read("", part, folder + "/" + name))


def declarations(roots: list, level: int) -> dict:
    """Index HIDL and AIDL instances using the board's declared framework compatibility level."""
    result = {}
    for root in roots:
        for hal in root.findall("hal"):
            if not int(hal.get("min-level", 0)) <= level <= int(hal.get("max-level", level)):
                continue
            if hal.get("override") == "true":
                raise ValueError("Unexpected HAL override: " + hal.findtext("name"))
            fmt = hal.get("format", "hidl")
            name = hal.findtext("name")
            versions = [v.text for v in hal.findall("version")]
            if fmt == "aidl" and not versions:
                versions = ["1"]
            for interface in hal.findall("interface"):
                for instance in interface.findall("instance"):
                    key = fmt, name, interface.findtext("name") + "/" + instance.text
                    result.setdefault(key, set()).update(versions)
            for fq in hal.findall("fqname"):
                if fmt == "aidl":
                    result.setdefault((fmt, name, fq.text), set()).update(versions)
                elif fmt == "hidl":
                    ver, endpoint = fq.text.split("::")
                    result.setdefault((fmt, name, endpoint), set()).add(ver.removeprefix("@"))
    return result


def matches(fmt: str, actual: str, wanted: str) -> bool:
    """Check same-major HIDL minor compatibility and minimum stable AIDL version."""
    low = wanted.split("-")[0]
    if fmt == "aidl":
        return int(actual) >= int(low)
    major, minor = map(int, actual.split("."))
    required, minimum = map(int, low.split("."))
    return major == required and minor >= minimum


def required(matrix, providers: dict) -> list[dict]:
    rows = []
    for hal in matrix.findall("hal"):
        if hal.get("optional") == "true":
            continue
        fmt = hal.get("format", "hidl")
        name = hal.findtext("name")
        versions = [v.text for v in hal.findall("version")] or (["1"] if fmt == "aidl" else [])
        interfaces = hal.findall("interface")
        if not interfaces or not versions or fmt not in {"hidl", "aidl"}:
            raise ValueError("Unsupported required declaration: " + name)
        for interface in interfaces:
            if not interface.findall("instance") or interface.findall("regex-instance"):
                raise ValueError("Unsupported required instance: " + name)
            for instance in interface.findall("instance"):
                endpoint = interface.findtext("name") + "/" + instance.text
                offered = sorted(providers.get((fmt, name, endpoint), ()))
                rows.append({"format": fmt, "name": name, "endpoint": endpoint, "required": versions,
                             "offered": offered, "compatible_declaration": any(
                                 matches(fmt, v, req) for req in versions for v in offered)})
    return rows


def inspect_vintf(fs) -> dict:
    device = [m for p in ("vendor", "odm") for m in manifests(fs, p)]
    framework = [m for p in ("system", "system_ext", "product") for m in manifests(fs, p)]
    if any(m.get("type") != "device" for m in device) or any(m.get("type") != "framework" for m in framework):
        raise ValueError("VINTF side mismatch")
    level = int(device[0].get("target-level"))
    if level != 5:
        raise ValueError("Unexpected VRX target level")
    hardware = declarations(device, level)
    platform = declarations(framework, level)
    if (("hidl", COMPOSER, "IComposer/display") in platform
            or hardware.get(("hidl", COMPOSER, "IComposer/default")) != {"2.3"}):
        raise ValueError("Inconsistent physical composer selection")
    vendor = ET.fromstring(fs.read("", "vendor", ROOT + "compatibility_matrix.xml"))
    versions = {}
    for kind in ("system-sdk", "vendor-ndk"):
        expected = {v.text for v in vendor.findall(kind + "/version")}
        present = {v.text for m in framework for v in m.findall(kind + "/version")}
        if expected != {"30"} or not expected <= present:
            raise ValueError("Board version missing: " + kind)
        versions[kind] = {"required": sorted(expected), "declared": sorted(present)}
    if b"ro.vndk.version=30" not in fs.read("", "vendor", "/default.prop").splitlines():
        raise ValueError("Board VNDK version mismatch")
    framework_needs = []
    for suffix in (str(level), "device"):
        path = "/system" + ROOT + "compatibility_matrix." + suffix + ".xml"
        matrix = ET.fromstring(fs.read("", "system", path))
        framework_needs.extend(required(matrix, hardware))
    board_needs = required(vendor, platform)
    return {"target_level": level, "versions": versions, "framework_needs": framework_needs,
            "board_needs": board_needs, "missing": [r for r in framework_needs + board_needs
                                                   if not r["compatible_declaration"]],
            "scope": "required HAL instances in level 5, device-specific and vendor matrices only",
            "libvintf_verified": False, "runtime_registration_verified": False}
