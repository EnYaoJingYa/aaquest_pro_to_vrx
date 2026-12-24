"""Validate the VRX observability contract against the assembled filesystems."""
from __future__ import annotations

import json
import re

from vrx_ext4 import tree
from vrx_sources import ROOT, factory


PATH = ROOT / "device/vrx-observability.json"
PARTS = ("system", "system_ext", "product", "vendor", "odm")
REQUIRED = {
    "camera_exposure",
    "hmd_imu",
    "controller_wireless",
    "controller_ring_light",
    "head_pose",
    "display_vsync",
    "display_submit",
    "panel_scan",
}
REQUIRED_FIELDS = ("stage", "producer", "consumer", "clock", "event_time", "unit")


def load() -> dict:
    data = json.loads(PATH.read_bytes(), object_pairs_hook=factory.unique_fields)
    if data.get("schema") != 1 or data.get("target") != "thinkreality_vrx":
        raise ValueError("Unsupported observability contract")
    return data


def _properties(data: bytes) -> dict[str, list[str]]:
    result = {}
    for line in data.decode("utf-8", errors="replace").splitlines():
        key, sep, value = line.partition("=")
        if sep and not line.startswith("#"):
            result.setdefault(key, []).append(value.strip())
    return result


def inspect(fs, sensors: dict, composer: dict, schedule: dict) -> dict:
    """Check that the signal contract, probes, display selection and defaults agree."""
    contract = load()
    names = [item.get("name") for item in contract["signals"]]
    if len(names) != len(set(names)) or set(names) != REQUIRED:
        raise ValueError("Incomplete observability signal set")
    for item in contract["signals"]:
        for field in REQUIRED_FIELDS:
            if not isinstance(item.get(field), str) or not item[field].strip():
                raise ValueError("Missing observability field: " + item["name"] + "." + field)
        for field in ("observation", "gaps"):
            if not isinstance(item.get(field), list) or not item[field] or any(
                    not isinstance(value, str) or not value.strip() for value in item[field]):
                raise ValueError("Invalid observability list: " + item["name"] + "." + field)

    probes = []
    for item in contract["manual_probes"]:
        path = item["binary"]
        inode = fs.volume("", "vendor").inode_at(path)
        if inode.i_mode.value >> 12 != 8 or not inode.i_mode.value & 0o111 or item["autostart"]:
            raise ValueError("Invalid manual diagnostic probe: " + path)
        probes.append({"binary": "/vendor" + path, "mode": item["mode"], "autostart": False})
    for part in PARTS:
        for path, inode in tree(fs.volume("", part)):
            if not path.endswith(".rc") or inode.i_mode.value >> 12 != 8:
                continue
            with inode.open() as stream:
                lines = stream.read().decode("utf-8", errors="replace").splitlines()
            for number, raw in enumerate(lines, 1):
                line = raw.split("#", 1)[0].strip()
                if not line:
                    continue
                for probe in probes:
                    if probe["binary"].rsplit("/", 1)[-1] in line:
                        raise ValueError(f"Diagnostic probe is referenced by init at {part}{path}:{number}")

    if (composer.get("selected") != "createClient_2_3" or not composer.get("simulated_lookup")
            or composer.get("strata_enabled_64", {}).get("unset") is not False
            or composer.get("strata_enabled_64", {}).get("default") is not False
            or composer.get("strata_enabled_64", {}).get("display") is not True):
        raise ValueError("Display observability selection changed")
    profile_names = [item.get("Name") for item in schedule.get("profiles", [])]
    if (profile_names != ["trackingPolicy", "mrSystemPolicy"]
            or schedule.get("extra_groups") != ["syncboss_events"]
            or schedule.get("unsupported_wake_affine") is not False
            or schedule.get("orchestrator_enabled") is not False):
        raise ValueError("Display/tracking scheduling contract changed")
    acquisition = sensors.get("acquisition", {})
    if (acquisition.get("android_release") != 12
            or acquisition.get("removed_boot_request", {}).get("client") != "/bin/qvrservicetest"
            or sensors.get("service_registry", {}).get("provider_processes") != 5):
        raise ValueError("Camera observability acquisition contract changed")

    default_off = set(contract["default_off_properties"])
    for part in PARTS:
        for path, inode in tree(fs.volume("", part)):
            if not path.endswith(".prop") or inode.i_mode.value >> 12 != 8:
                continue
            with inode.open() as stream:
                props = _properties(stream.read())
            for key in default_off:
                for value in props.get(key, []):
                    if value.lower() not in ("", "0", "false"):
                        raise ValueError(f"Default-on trace property: {part}{path}:{key}={value}")

    return {
        "contract": "device/vrx-observability.json",
        "signals": names,
        "signal_count": len(names),
        "manual_probes": probes,
        "default_off_properties": sorted(default_off),
        "display_client": composer["selected"],
        "schedule_profiles": profile_names,
        "qvr_boot_request_removed": True,
        "device_measurements_verified": False,
    }
