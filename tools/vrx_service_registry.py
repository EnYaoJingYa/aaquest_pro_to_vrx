"""Canonical Quest-on-VRX sensor service registry and assembly validation."""
from __future__ import annotations

import json
import re
from collections import Counter
import xml.etree.ElementTree as ET

from vrx_ext4 import tree
from vrx_sources import PRO, ROOT, factory
from vrx_vintf import manifests


PATH = ROOT / "device/vrx-services.json"
PARTS = ("system", "system_ext", "product", "vendor", "odm")


def load() -> dict:
    data = json.loads(PATH.read_bytes(), object_pairs_hook=factory.unique_fields)
    if data.get("schema") != 1 or data.get("target") != "thinkreality_vrx":
        raise ValueError("Unsupported service registry")
    return data


def sensor_manifest_apis() -> set[str]:
    """Return the three Quest sensor APIs declared in the shared VRX vendor fragment."""
    return {
        interface["api"]
        for service in load()["providers"]
        if service["sensor_manifest"]
        for interface in service["interfaces"]
        if interface["role"] == "quest-sensor"
        and interface["name"].startswith("vendor.oculus.hardware.sensors@1.0::")
    }


def _init_interface(name: str) -> str:
    prefix, instance = name.rsplit("/", 1)
    return prefix + " " + instance


def _parse_hidl(name: str) -> tuple[str, str, str, str]:
    prefix, instance = name.rsplit("/", 1)
    package_version, interface = prefix.rsplit("::", 1)
    package, version = package_version.rsplit("@", 1)
    return package, version, interface, instance


def _manifest_counts(fs) -> Counter:
    counts = Counter()
    for part in PARTS:
        for root in manifests(fs, part):
            for hal in root.findall("hal"):
                fmt = hal.get("format", "hidl")
                package = hal.findtext("name")
                versions = [version.text for version in hal.findall("version")]
                if fmt == "aidl" and not versions:
                    versions = ["1"]
                if fmt == "hidl":
                    for interface in hal.findall("interface"):
                        for instance in interface.findall("instance"):
                            for version in versions:
                                counts[f"{package}@{version}::{interface.findtext('name')}/{instance.text}"] += 1
                    for fqname in hal.findall("fqname"):
                        version, endpoint = fqname.text.split("::", 1)
                        counts[f"{package}@{version.removeprefix('@')}::{endpoint}"] += 1
                elif fmt == "aidl":
                    for interface in hal.findall("interface"):
                        for instance in interface.findall("instance"):
                            counts[f"{package}/{interface.findtext('name')}/{instance.text}"] += 1
                    for fqname in hal.findall("fqname"):
                        counts[f"{package}/{fqname.text}"] += 1
    return counts


def _rc_lines(fs):
    for part in PARTS:
        for path, inode in tree(fs.volume("", part)):
            if path.endswith(".rc") and inode.i_mode.value >> 12 == 8:
                with inode.open() as stream:
                    text = stream.read().decode("utf-8", errors="replace")
                for number, raw in enumerate(text.splitlines(), 1):
                    line = raw.split("#", 1)[0].strip()
                    if line:
                        yield part + path, number, line


def _has_token(line: str, token: str) -> bool:
    return re.search(r"(?<![A-Za-z0-9_-])" + re.escape(token) + r"(?![A-Za-z0-9_-])", line) is not None


def _manifest_present(fs, path: str) -> bool:
    for part in PARTS:
        try:
            fs.volume("", part).inode_at(path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        return True
    return False


def _properties(data: bytes) -> dict[str, list[str]]:
    result = {}
    for line in data.decode("utf-8", errors="replace").splitlines():
        key, sep, value = line.partition("=")
        if sep and not line.startswith("#"):
            result.setdefault(key, []).append(value)
    return result


def inspect(fs, sources, config: dict, board: dict, framework: dict, interfaces: dict) -> dict:
    """Require one owner per provided interface and reject excluded hardware paths."""
    from vrx_tracking import endpoints

    registry = load()
    rc_offers = Counter()
    for _, _, line in _rc_lines(fs):
        if line.startswith("interface "):
            rc_offers[line.removeprefix("interface ").strip()] += 1
    manifest_counts = _manifest_counts(fs)
    provided_interfaces = {}
    providers = []
    seen_services = set()
    for provider in registry["providers"]:
        service = provider["service"]
        if service in seen_services:
            raise ValueError("Duplicate provider service in registry: " + service)
        seen_services.add(service)
        stanzas_for_part = board if provider["partition"] == "vendor" else framework
        row = stanzas_for_part.get(service)
        expected_interfaces = sorted(_init_interface(item["name"]) for item in provider["interfaces"])
        if not row:
            raise ValueError("Missing registry service: " + service)
        if (row["program"] != provider["program"] or row["rc"] != provider["rc"]
                or row["class"] != [provider["class"]] or row["user"] != ["system"]
                or row.get("group") != provider["groups"] or row["args"]
                or row["disabled"] or not row.get("oneshot") or row["onrestart"]
                or sorted(row["interfaces"]) != expected_interfaces):
            raise ValueError("Service registry mismatch: " + service)
        for manifest in provider["manifests"]:
            if not _manifest_present(fs, manifest):
                raise ValueError("Missing registry manifest: " + manifest)
        rows = []
        for interface in provider["interfaces"]:
            if not (ROOT / interface["implementation"]).is_file():
                raise ValueError("Missing registry implementation: " + interface["implementation"])
            name = interface["name"]
            if name in provided_interfaces:
                raise ValueError("Duplicate service interface in registry: " + name)
            provided_interfaces[name] = interface
            if rc_offers[_init_interface(name)] != 1:
                raise ValueError("Interface must have one init owner: " + name)
            _, version, _, _ = _parse_hidl(name)
            if manifest_counts[name] != 1:
                raise ValueError("Interface must be declared once: " + name)
            if interface["role"] == "quest-sensor":
                actual = interfaces.get(interface["api"])
                if (not actual or actual["reference"] != name
                        or set(actual["consumer_references"]) != set(interface["consumers"])
                        or actual["board_declarations"] != [version]):
                    raise ValueError("Quest sensor registry mismatch: " + interface["api"])
            rows.append({"name": name, "api": interface["api"], "role": interface["role"],
                         "state": interface["state"], "implementation": interface["implementation"]})
        providers.append({"service": service, "partition": provider["partition"],
                          "program": provider["program"], "rc": provider["rc"],
                          "class": provider["class"], "lifecycle": provider["lifecycle"],
                          "interfaces": rows, "no_cascading_restart": True})

    declared_sensor = {row["reference"] for row in interfaces.values() if row["board_declarations"]}
    expected_sensor = {
        interface["name"]
        for interface in provided_interfaces.values()
        if interface["role"] == "quest-sensor"
    }
    if declared_sensor != expected_sensor:
        raise ValueError("Undeclared Quest sensor provider in assembled images")

    not_provided = []
    for item in registry["not_provided"]:
        name = item["interface"]
        if name in provided_interfaces or rc_offers[_init_interface(name)]:
            raise ValueError("Excluded interface is offered: " + name)
        if manifest_counts[name]:
            raise ValueError("Excluded interface is declared: " + name)
        if item["api"] in interfaces:
            actual = interfaces.get(item["api"])
            if (not actual or actual["reference"] != name or actual["board_declarations"]
                    or set(actual["consumer_references"]) != set(item["consumers"])):
                raise ValueError("Unavailable interface contract changed: " + item["api"])
        not_provided.append({"interface": name, "api": item["api"], "kind": item["kind"],
                             "policy": item["policy"], "consumers": item["consumers"],
                             "reason": item["reason"], "declared": False})

    excluded_names = [item["name"] for item in registry["excluded_services"]]
    for location, number, line in _rc_lines(fs):
        for name in excluded_names:
            if _has_token(line, name):
                raise ValueError(f"Excluded service reference at {location}:{number}: {name}")
    for path in registry["forbidden_binaries"]:
        part, _, relative = path.strip("/").partition("/")
        try:
            fs.volume("", part).inode_at("/" + relative)
        except FileNotFoundError:
            continue
        raise ValueError("Excluded hardware binary present: " + path)
    excluded_properties = set(registry["excluded_properties"])
    for part in PARTS:
        for path, inode in tree(fs.volume("", part)):
            if not path.endswith(".prop") or inode.i_mode.value >> 12 != 8:
                continue
            with inode.open() as stream:
                props = _properties(stream.read())
            for key in excluded_properties:
                if any(value for value in props.get(key, [])):
                    raise ValueError(f"Excluded property remains in {part}{path}: {key}")

    tracking = registry["tracking_framework"]
    installed_manifest = fs.read("", "system_ext", "/etc/vintf/manifest/tracking_manifest.xml")
    installed = endpoints(installed_manifest)
    pro = endpoints(sources.read(PRO, "system_ext", "/etc/vintf/manifest/tracking_manifest.xml"))
    retained = set(tracking["retained_endpoints"])
    removed = set(tracking["removed_vs_pro"])
    if (installed != retained or installed & removed or retained | removed != pro
            or any(manifest_counts[name] for name in removed)):
        raise ValueError("Tracking framework endpoint registry mismatch")

    unsupported = config["unsupported_features"]
    for part in ("system_ext", "product", "vendor", "odm"):
        for path, inode in tree(fs.volume("", part)):
            if "/etc/permissions/" not in path or not path.endswith(".xml") or inode.i_mode.value >> 12 != 8:
                continue
            with inode.open() as stream:
                root = ET.fromstring(stream.read())
            advertised = {node.get("name") for node in root.iter("feature")}
            for feature in unsupported:
                if feature in advertised:
                    raise ValueError("Unsupported hardware feature advertised: " + feature)

    return {
        "registry": "device/vrx-services.json",
        "provider_processes": len(providers),
        "provided_interfaces": len(provided_interfaces),
        "providers": providers,
        "not_provided": not_provided,
        "excluded_services": [item["name"] for item in registry["excluded_services"]],
        "excluded_init_references": 0,
        "excluded_property_references": 0,
        "tracking_framework": {
            "source": tracking["source"], "retained": sorted(installed),
            "removed_vs_pro": sorted(removed), "matches_registry": True,
        },
        "unsupported_features_absent": sorted(unsupported),
        "runtime_isolation_verified": False,
        "service_registration_verified": False,
        "device_verified": False,
    }
