"""Check interaction between the five unsigned B development filesystems without mounting them."""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
from pathlib import Path
import json
import re

from ext4 import Volume
from vrx_ext4 import attrs, symlink_attrs
from vrx_inspect import manifest_entries
from vrx_vintf import inspect_vintf
from vrx_charger import inspect_charger
from vrx_abi import Imports, inspect_composer, inspect_services
from vrx_services import sensor_consumers, tracking_comparison
import vrx_controller
import vrx_cms
import vrx_adbd
import vrx_tracking
import vrx_camera_modes
import vrx_camera
import vrx_display
import vrx_observability
from vrx_radio import radio_inventory
from vrx_policy import compile_policy, inspect_mappings
from vrx_schedule import inspect_schedule
from vrx_sources import PRO, Sources, factory
from vrx_b_layout import plan_b


class Assembled:
    """Read back the generated filesystems, refusing mixed targets and stale reports."""

    def __init__(self, base: Path, stack: ExitStack, sources: Sources, config: dict):
        self.readers = stack.enter_context(ExitStack())
        self.volumes = {}
        self.snapshots = {}
        self.images = {}
        for part in factory.raw.DYNAMIC:
            target = part + "_b"
            folder = base / target
            path = folder / (target + ".img")
            receipt = folder / "report.json"
            self.snapshots[receipt] = factory.stamp(receipt)
            report = json.loads(receipt.read_bytes(), object_pairs_hook=factory.unique_fields)
            if (report["target"] != target or report["board"] != config["target"]
                    or report["e2fsck"] != 0 or report["stage"] != "ext4_only"):
                raise ValueError("Incorrect development report: " + target)
            for name, pin in report["source_sha256"].items():
                if sources.pins[name]["sha256"] != pin:
                    raise ValueError("Stale source lock: " + name)
            self.snapshots[path] = factory.verify_file(path, report)
            self.volumes[part] = Volume(self.readers.enter_context(path.open("rb")))
            self.images[target] = {"bytes": report["bytes"], "sha256": report["sha256"]}

    def volume(self, system: str, partition: str) -> Volume:
        return self.volumes[partition]

    def read(self, system: str, partition: str, path: str) -> bytes:
        with self.volumes[partition].inode_at(path).open() as stream:
            return stream.read()

    def release_images(self):
        """Release Windows file handles before the long in-memory policy compilation."""
        self.readers.close()
        self.volumes.clear()
        self.finish()

    def finish(self):
        for path, stamp in self.snapshots.items():
            if factory.stamp(path) != stamp:
                raise ValueError("Assembly input changed while reading " + str(path))


def audit_policy(base: Path, config: dict) -> dict:
    """Run the additional assertions with no changes to init or to any image."""
    with ExitStack() as stack, Sources() as sources:
        fs = Assembled(base, stack, sources, config)
        policy = inspect_mappings(fs, sources)
        policy.update(compile_policy(fs, sources, audit=True, cache_dir=base / ".cache" / "policy"))
        fs.finish()
        return {"images": fs.images, "selinux": policy, "flash_ready": False,
                "device_access": False, **sources.report()}


def inspect_assembly(base: Path, config: dict, public_key: bytes) -> dict:
    """Check actual cross-partition values and report constraints separately from build success."""
    with ExitStack() as stack, Sources() as sources:
        fs = Assembled(base, stack, sources, config)
        with sources.source(factory.SUPER).open("rb") as stream:
            layout = factory.raw.read_layout(stream, 1, sources.pins[factory.SUPER]["bytes"])
        group = "qti_dynamic_partitions_b"
        maximum = layout["groups"][group]
        for name, item in fs.images.items():
            factory_entry = layout["partitions"][name]
            if factory_entry["group"] != group:
                raise ValueError("Unexpected board partition group")
            item["factory_bytes"] = factory_entry["bytes"]
            item["excess_bytes"] = max(0, item["bytes"] - item["factory_bytes"])
        plain_size = sum(info["bytes"] for info in fs.images.values())
        candidate = plan_b(layout, {name: item["bytes"] for name, item in fs.images.items()})

        props = {}
        for part, path in (("system", "/system/build.prop"), ("system_ext", "/etc/build.prop"),
                           ("vendor", "/default.prop"), ("vendor", "/build.prop"),
                           ("odm", "/etc/build.prop"), ("product", "/etc/build.prop")):
            for line in fs.read("", part, path).decode().splitlines():
                key, sep, value = line.partition("=")
                if sep and not line.startswith("#"):
                    props.setdefault(key, []).append([part + path, value])
        controller = config["controller"]["mode_candidate"]
        panel = config["display"]
        requirements = {
            "persist.sys.usb.config": [["system/system/build.prop", "adb"]],
            "persist.vendor.usb.config": [["vendor/default.prop", "adb"]],
            "ro.ovr.timewarpViewportWidth": [["product/etc/build.prop", str(panel["eyes"] * panel["eye_width"])]],
            "ro.device.feature.tracking.default_controller_type": [["odm/etc/build.prop", controller]],
        }
        if {v for _, v in props.get("ro.adb.secure", [])} != {"1"}:
            raise ValueError("USB authentication setting mismatch")
        if fs.read("", "system", "/adb_keys") != public_key:
            raise ValueError("Unexpected ADB key")
        pro_odm = sources.volume(PRO, "odm")
        for path in ("/etc/thread_priority.cfg",
                     "/etc/permissions/privapp-permissions-com.meta.xr.xml"):
            if fs.read("", "odm", path) != sources.read(PRO, "odm", path):
                raise ValueError("Missing Quest system configuration: " + path)
            if attrs(fs.volume("", "odm").inode_at(path)) != attrs(pro_odm.inode_at(path)):
                raise ValueError("Quest system configuration metadata mismatch: " + path)
        for path in ("/etc/openxr", "/etc/openxr/1"):
            if attrs(fs.volume("", "odm").inode_at(path), directory=True) != attrs(
                    pro_odm.inode_at(path), directory=True):
                raise ValueError("Quest OpenXR runtime directory metadata mismatch: " + path)
        for path in ("/etc/openxr/1/active_runtime.aarch64.json",
                     "/etc/openxr/1/active_runtime.armv7a-vfp.json"):
            actual = fs.volume("", "odm").inode_at(path)
            expected = pro_odm.inode_at(path)
            if (symlink_attrs(actual) != symlink_attrs(expected)
                    or actual.readlink() != expected.readlink()):
                raise ValueError("Quest OpenXR runtime link mismatch: " + path)
        early_usb_debug = vrx_adbd.inspect(fs, sources, public_key, config)
        requirements.update({
            "ro.build.type": [["system/system/build.prop", "userdebug"]],
            "ro.debuggable": [["system/system/build.prop", "1"]],
            "ro.secure": [["system/system/build.prop", "1"]],
            "service.adb.root": [["system/system/build.prop", "1"]],
        })
        for key, expected in requirements.items():
            if props.get(key) != expected:
                raise ValueError("Inconsistent cross-partition default: " + key)
        profile = fs.read("", "system", "/system/etc/trackingservice.cfg")
        actual = re.findall(rb'(?m)^nice_constellation\s*=\s*"(\w+)"$', profile.split(b"[", 1)[0])
        if actual != [controller.lower().encode()]:
            raise ValueError("Controller profile mismatch")
        requirements["ro.adb.secure"] = props["ro.adb.secure"]
        entries = manifest_entries(fs, "", "vendor")
        vintf = inspect_vintf(fs)
        imports = Imports(fs)
        charger = inspect_charger(fs, sources, props, imports)
        services = inspect_services(fs, imports)
        composer = inspect_composer(fs, sources, services)
        composer["selection"] = vrx_display.inspect(fs, sources)
        if {"debug.sf.hwc_service_name", "ro.ovr.hwc_service_name"} & props.keys():
            raise ValueError("Unexpected display service override")
        from vrx_head_imu import LIB, PROGRAM
        sensors = sensor_consumers(fs, sources, config)
        for path in (PROGRAM, LIB, vrx_controller.PROGRAM, *vrx_controller.LIBRARIES):
            row = imports.inspect(fs.read("", "vendor", path), vendor=True)
            if row["missing_libraries"] or row["unresolved"] or row["name_only"]:
                raise ValueError("Incomplete sensor service dependencies for " + path)
            services["/vendor" + path] = row
        wear = imports.inspect(fs.read("", "system_ext", "/bin/vrx-wear"))
        if wear["missing_libraries"] or wear["unresolved"] or wear["name_only"]:
            raise ValueError("Wear service platform dependencies incomplete")
        services["/system_ext/bin/vrx-wear"] = wear
        camera_binary = fs.read("", "system_ext", "/bin/vrx-camera")
        camera_imports = imports.inspect(camera_binary)
        if (camera_imports["missing_libraries"] or camera_imports["unresolved"] or
                camera_imports["name_only"]):
            raise ValueError("Camera provider dependencies incomplete")
        services["/system_ext/bin/vrx-camera"] = camera_imports
        camera_provider = vrx_camera.inspect(
            fs, sources, config, imports, sensors["stanzas"])
        tracking = tracking_comparison(fs, sources, imports)
        tracker = vrx_tracking.inspect(fs, sources, config, imports)
        camera_requests = vrx_camera_modes.inspect(fs, sources, config)
        import vrx_xr_runtime
        xr_runtime = vrx_xr_runtime.inspect(fs, sources)
        camera_observer = fs.read("", "vendor", "/bin/vrx-camera-observe")
        camera_imports = imports.inspect(camera_observer, vendor=True)
        if (b"libqvrcamera_client.qti.so\0" not in camera_observer or
                b"--detailed\0" not in camera_observer or
                b"yuv420\0" not in camera_observer or
                camera_imports["missing_libraries"] or camera_imports["unresolved"] or
                camera_imports["name_only"]):
            raise ValueError("Incomplete read-only QVR camera observer")
        camera_observer_report = {
            "binary": "/vendor/bin/vrx-camera-observe",
            "sha256": hashlib.sha256(camera_observer).hexdigest(),
            "imports": camera_imports,
            "autostart": False,
            "provider_registered": False,
            "supports_detailed": True,
            "formats": ["y8", "raw10", "yuv420"],
            "device_access": False,
        }
        receiver = radio_inventory(fs, entries, sources)
        receiver["pairing"] = vrx_controller.inspect(fs, sensors["stanzas"], entries)
        receiver["pairing"]["scan"] = vrx_cms.inspect(fs, sources, imports)
        policy = inspect_mappings(fs, sources)
        schedule = inspect_schedule(fs)
        observability = vrx_observability.inspect(fs, sensors, composer["selection"], schedule)
        policy.update(compile_policy(fs, sources, audit=False, cache_dir=base / ".cache" / "policy"))
        fs.finish()
        return {
            "flash_ready": False, "device_access": False, "images": fs.images,
            "scope": "unsigned ext4 vs S1154 slot 1, excluding COW and AVB",
            "b_allocation": candidate,
            "total_filesystem_bytes": plain_size, "group_limit_bytes": maximum,
            "exceeds_factory_partition": [name for name, item in fs.images.items() if item["excess_bytes"]],
            "static_properties": requirements, "controller_mode": controller, "receiver": receiver,
            "selinux": policy, "xr_scheduling": schedule,
            "observability": observability,
            "vintf": vintf, "charger": charger, "direct_imports": services, "composer": composer,
            "sensors": sensors, "camera_provider": camera_provider,
            "xr_runtime": xr_runtime,
            "tracking_clients": tracking, "tracking": tracker, "sources": sources.report(),
            "camera_requests": camera_requests, "camera_observer": camera_observer_report,
            "early_usb_debug": early_usb_debug,
            "full_vintf_checked": False, "root_verified": False, "camera_timing_verified": False,
            "factory_super_sha256": sources.report()["source_sha256"][factory.SUPER],
        }
