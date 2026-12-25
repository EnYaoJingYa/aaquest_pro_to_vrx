"""Offline development entry for ThinkReality VRX. No device operations."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "toolchain/local/python-ext4")]

import vrx_charger
import vrx_adbd
import vrx_camera_modes
import vrx_tracking
from vrx_ext4 import Filesystem, attrs, symlink_attrs, verify_tools
from vrx_policy import install_vendor_policy, install_extension_policy, remove_board_cache
from vrx_schedule import install_groups, install_profiles
from vrx_sources import BOARD, PRO, Q2, Sources, factory, machine


def development_key() -> bytes:
    """Require exactly the enrolled host public key. Never use the executing user's key implicitly."""
    location = ROOT / "inputs/device/adb"
    key = location / "adbkey.pub"
    pin = location / "adbkey.sha256"
    for path in (key, pin):
        if factory.stamp(path)[2] > 2048:
            raise ValueError("Unexpected ADB identity file size")
    fields = key.read_bytes().strip().split()
    if len(fields) != 2 or fields[1] != b"vrx-dev":
        raise ValueError("Unexpected ADB identity record")
    public = base64.b64decode(fields[0], validate=True)
    if len(public) != 524 or hashlib.sha256(public).hexdigest() != pin.read_text("ascii").strip():
        raise ValueError("Development key does not match enrolled fingerprint")
    return fields[0] + b" vrx-dev\n"


def change_property(data: bytes, name: str, original: str, value: str) -> bytes:
    """Refuse implicit overrides and changed upstream defaults."""
    matches = re.findall(rb"(?m)^" + re.escape(name.encode()) + rb"=(.*)$", data)
    if matches != [original.encode()]:
        raise ValueError("Unexpected value for " + name)
    return re.sub(rb"(?m)^" + re.escape(name.encode()) + rb"=.*$", f"{name}={value}".encode(), data)


def without_usb_override(data: bytes) -> bytes:
    """Leave one framework default in system. The other Pro partitions default to none."""
    if [line for line in data.splitlines() if line.startswith(b"persist.sys.usb.config=")] != [
        b"persist.sys.usb.config=none"
    ]:
        raise ValueError("Unexpected USB default")
    return re.sub(rb"(?m)^persist\.sys\.usb\.config=none\n", b"", data)


def product(fs: Filesystem, sources: Sources, config: dict) -> dict:
    """Use the VRX full panel width and remove unsupported hardware declarations."""
    screen = config["display"]
    width = screen["eye_width"] * screen["eyes"]
    prop = "/etc/build.prop"
    data = without_usb_override(fs.original(prop))
    from vrx_iad import fixed_profile as iad_profile
    data = vrx_charger.product_config(fs, data, iad_profile(sources, config))
    data = vrx_tracking.product_properties(data)
    fs.write(prop, change_property(data, "ro.ovr.timewarpViewportWidth", "3600", str(width)))
    for feature in config["unsupported_features"]:
        path = f"/etc/permissions/{feature}.xml"
        root = ET.fromstring(fs.original(path))
        if [(item.tag, item.get("name")) for item in root] != [("feature", feature)]:
            raise ValueError("Unexpected feature file: " + path)
        fs.remove(path)
    modes = vrx_camera_modes.install(fs, sources, config, "product")
    return {**fs.finish(), "camera_requests": modes}


def system_ext(fs: Filesystem, sources: Sources, config: dict) -> dict:
    """Keep the physical display on the board composer during basic display bring-up."""
    prop = "/etc/build.prop"
    data = without_usb_override(fs.original(prop))
    # The board does not supply the Seacliff writeback configuration. Do not
    # request that path or advertise an unmeasured panel orientation.
    for line in (b"ro.vros.composer.cac_mode=writeback", b"ro.vros.composer.orientation=ROTATION_180"):
        if data.splitlines().count(line) != 1:
            raise ValueError("Unrecognized Pro display profile")
        data = data.replace(line + b"\n", b"")
    service = "/etc/init/vendor.oculus.hardware.composer-service.rc"
    board_rc = sources.read(BOARD, "vendor", "/etc/init/vendor.qti.hardware.display.composer-service.rc")
    if (b"service vendor.qti.hardware.display.composer " not in board_rc or
            b"setprop debug.sf.hwc_service_name display" not in fs.original(service)):
        raise ValueError("Unexpected stock display service binding")
    from vrx_vintf import select_board
    fs.remove(service)
    select_board(fs, sources)
    from vrx_wear import install_service
    install_extension_policy(fs, sources)
    wear = install_service(fs, sources)
    import vrx_iad
    iad = vrx_iad.install(fs, sources, config)
    import vrx_camera
    camera = vrx_camera.install(fs, sources, config)
    from vrx_devicecert import install_system_ext as install_devicecert
    from vrx_devicecert import verify as verify_devicecert
    devicecert = install_devicecert(fs, sources)
    verify_devicecert(fs, devicecert)
    import vrx_cms
    scan = vrx_cms.install(fs, sources)
    tracking = vrx_tracking.install(fs, sources, config)
    import vrx_deviceid
    deviceid = vrx_deviceid.install(fs)
    install_groups(fs)
    fs.write(prop, data)
    result = fs.finish()
    result.update(physical_composer="vendor.qti.hardware.display.composer", panel_orientation_verified=False,
                  xr_display_verified=False, wear=wear, iad=iad, camera=camera,
                  devicecert=devicecert,
                  tracking=tracking, deviceid=deviceid, pairing_scan=scan)
    return result


def install_vendor_labels(fs: Filesystem) -> None:
    """Combine changes from board services before writing each shared label file."""
    from vrx_display import CONTEXTS as display
    from vrx_head_imu import CONTEXTS as imu
    from vrx_controller import CONTEXTS as controller
    from vrx_radio import HW_LABELS, receiver_labels
    from vrx_tracking import MR_VENDOR_CONTEXTS
    for kind in sorted(imu.keys() | controller.keys() | display.keys()):
        rules = [*imu.get(kind, ()), *controller.get(kind, ()), *display.get(kind, ())]
        path = "/etc/selinux/vendor_" + kind + "_contexts"
        labels = fs.original(path).rstrip(b"\n") + b"\n"
        if path == HW_LABELS:
            labels = receiver_labels(labels)
        for key, label in rules:
            if key in labels:
                raise ValueError("Conflicting service label")
            labels += key + b" u:object_r:" + label + b":s0\n"
        if kind == "file":
            existing = {line.split()[0] for line in labels.splitlines() if line.split()}
            for key, label in MR_VENDOR_CONTEXTS:
                if key in existing:
                    raise ValueError("Conflicting MR library file context")
                labels += key + b" " + label + b"\n"
        fs.write(path, labels)


def vendor(fs: Filesystem, sources: Sources, config: dict) -> dict:
    """Install board services, the controller owner and the on-demand receiver diagnostic."""
    from vrx_native import OBSERVER, compile_observer, ndk
    from vrx_camera_observe import NAME as CAMERA_OBSERVER, compile_camera_observe
    from vrx_radio import select_receiver
    from vrx_services import QVR_RC, acquisition_rc

    path = "/default.prop"
    data = fs.original(path)
    usb = fs.original("/etc/init/hw/init.qcom.usb.rc")
    framework = sources.read(PRO, "system", "/system/etc/init/hw/init.usb.configfs.rc")
    if (b"ro.adb.secure=1" not in data.splitlines()
            or b"persist.vendor.usb.config=" in data + fs.original("/build.prop")
            or b"setprop sys.usb.config ${persist.vendor.usb.config}" not in usb
            or b"on property:sys.usb.config=adb && property:sys.usb.configfs=1" not in framework):
        raise ValueError("Unexpected USB configuration chain")
    fs.write(path, data.rstrip(b"\n") + b"\npersist.vendor.usb.config=adb\n")
    usb_runtime = vrx_adbd.install_runtime(fs)
    select_receiver(fs)
    from vrx_display import install as install_display
    display = install_display(fs, sources)
    install_vendor_labels(fs)
    composer = (
        "/lib64/hw/vendor.oculus.hardware.graphics.composer@1.1-impl-seacliff.so",
        "/lib/hw/vendor.oculus.hardware.graphics.composer@1.1-impl-seacliff.so",
        "/lib64/vendor.oculus.hardware.graphics.composer@1.0.so",
        "/lib/vendor.oculus.hardware.graphics.composer@1.0.so",
        "/lib64/vendor.oculus.hardware.graphics.composer@1.1.so",
        "/lib/vendor.oculus.hardware.graphics.composer@1.1.so",
        "/etc/vintf/manifest/vendor.oculus.hardware.graphics.composer@1.1-impl-seacliff.xml",
    )
    pro_odm = sources.volume(PRO, "odm")
    for path in composer:
        fs.write(path, sources.read(PRO, "odm", path), attrs(pro_odm.inode_at(path)))
    fs.write(QVR_RC, acquisition_rc(sources))
    api = install_vendor_policy(fs, sources)
    install_profiles(fs, sources)
    from vrx_wear import install_manifest
    install_manifest(fs, sources)
    from vrx_services import SENSOR_MANIFEST, sensor_manifest
    fs.write(SENSOR_MANIFEST, sensor_manifest(sources), attrs(fs.volume.inode_at("/etc/vintf/manifest/power.xml")))
    from vrx_tracking import install_vendor_runtime as install_mr_runtime
    mr_runtime = install_mr_runtime(fs, sources)
    from vrx_head_imu import install as install_imu
    imu = install_imu(fs, sources, config)
    from vrx_controller import install as install_controller
    controller = install_controller(fs, sources, config)
    from vrx_devicecert import install_manifest as install_devicecert_manifest
    from vrx_devicecert import verify_manifest as verify_devicecert_manifest
    devicecert_manifest = install_devicecert_manifest(fs, sources)
    verify_devicecert_manifest(fs, devicecert_manifest)
    metadata = attrs(fs.volume.inode_at("/bin/controller_service_test"))
    if metadata != (0, 2000, 0o100755, b"u:object_r:vendor_file:s0\0"):
        raise ValueError("Unexpected vendor executable metadata")
    fs.write("/bin/" + OBSERVER, compile_observer(fs.work, sources), metadata)
    camera_observer = compile_camera_observe(fs.work, sources)
    fs.write("/bin/" + CAMERA_OBSERVER, camera_observer, metadata)
    result = fs.finish()
    result.update(display=display, policy_api=api, usb_default="adb", existing_userdata_verified=False, compiler=ndk.NDK, imu=imu,
                  controller=controller, devicecert_manifest=devicecert_manifest,
                  nordic_observer={"binary": "/vendor/bin/" + OBSERVER, "autostart": False,
                                   "receiver_time": "CLOCK_BOOTTIME", "output_time": "CLOCK_MONOTONIC",
                                   "device_verified": False},
                  composer_passthrough=list(composer),
                  camera_observer={"binary": "/vendor/bin/" + CAMERA_OBSERVER, "autostart": False,
                                   "sha256": hashlib.sha256(camera_observer).hexdigest(),
                                   "device_verified": False},
                  mr_runtime=mr_runtime, usb_runtime=usb_runtime)
    return result


def ring_profile(sources: Sources, config: dict) -> tuple[bytes, bytes]:
    """Bind machine selection and engine mode to the same reference, without copying firmware."""
    from vrx_inspect import tracking_modes
    modes = tracking_modes(sources, Q2)
    if config["controller"]["mode_candidate"] != modes["controller"] or modes["controller"] != "JEDI":
        raise ValueError("Unsupported controller type")
    for name in ("default", "handsAndControllers"):
        slots = modes["modes"][name]
        if not slots["ring"] or not slots["ring"] == slots["exposure"] == slots["led"]:
            raise ValueError("Inconsistent reference ring timing")
    tracking = sources.read(Q2, "system", "/system/etc/trackingservice.cfg")
    selection = b'nice_constellation = "jedi"'
    if tracking.split(b"[", 1)[0].splitlines().count(selection) != 1:
        raise ValueError("Missing Quest 2 engine selection")
    return tracking, b"ro.device.feature.tracking.default_controller_type=" + modes["controller"].encode()


def odm(fs: Filesystem, sources: Sources, config: dict) -> dict:
    """Keep board hardware defaults, add the Quest system configuration and XR package."""
    _, mode = ring_profile(sources, config)
    remove_board_cache(fs, sources)
    prop = "/etc/build.prop"
    data = fs.original(prop)
    if mode.split(b"=")[0] in data:
        raise ValueError("Conflicting board controller mode")
    fs.write(prop, data.rstrip(b"\n") + b"\n" + mode + b"\n")
    package = "/apex/com.meta.xr.apex"
    original = sources.volume(PRO, "odm")
    fs.mkdir("/apex", attrs(original.inode_at("/apex"), directory=True))
    from vrx_xr_runtime import install_new as install_xr_runtime
    xr_runtime = install_xr_runtime(fs, sources)
    openxr_dirs = ("/etc/openxr", "/etc/openxr/1")
    for path in openxr_dirs:
        fs.mkdir(path, attrs(original.inode_at(path), directory=True))
    openxr_links = (
        "/etc/openxr/1/active_runtime.aarch64.json",
        "/etc/openxr/1/active_runtime.armv7a-vfp.json",
    )
    for path in openxr_links:
        inode = original.inode_at(path)
        fs.symlink(path, inode.readlink().decode("ascii"), symlink_attrs(inode))
    system_configs = (
        "/etc/thread_priority.cfg",
        "/etc/permissions/privapp-permissions-com.meta.xr.xml",
    )
    permissions = "/etc/permissions"
    try:
        fs.volume.inode_at(permissions)
    except FileNotFoundError:
        fs.mkdir(permissions, attrs(original.inode_at(permissions), directory=True))
    for path in system_configs:
        fs.write(path, sources.read(PRO, "odm", path), attrs(original.inode_at(path)))
    requests = vrx_camera_modes.install(fs, sources, config, "odm")
    # The rebuilt XR APEX contains its 65 MiB AVB-signed payload plus the ZIP
    # directory/signature block. Keep at least one MiB for filesystem metadata.
    result = fs.finish(grow_mib=65)
    from vrx_xr_runtime import verify_image as verify_xr_runtime_image
    verify_xr_runtime_image(fs.work / "candidate.img", xr_runtime)
    result.update(controller_mode_candidate="JEDI", controller_firmware_included=False,
                  camera_requests=requests, pro_system_configs=list(system_configs),
                  xr_runtime=xr_runtime,
                  openxr_runtime={"directories": list(openxr_dirs), "links": list(openxr_links)},
                  xr_mount_verified=False)
    return result


def system(fs: Filesystem, sources: Sources, config: dict) -> dict:
    """Prepare the Pro system filesystem with S1154 library coverage and secure host trust."""
    if config["usb"] != {"authentication": True, "transport": "usb", "shell_target": "root"}:
        raise ValueError("Unsupported debug policy")
    key = development_key()
    context = fs.original("/system/etc/selinux/plat_file_contexts")
    if not re.search(rb"(?m)^/adb_keys\s+u:object_r:adb_keys_file:s0$", context):
        raise ValueError("Missing adb_keys SELinux rule")
    fs.write("/adb_keys", key, (0, 0, 0o100640, b"u:object_r:adb_keys_file:s0\0"))
    prop = "/system/build.prop"
    data = change_property(fs.original(prop), "persist.sys.usb.config", "none", "adb")
    if b"ro.adb.secure=1" not in data.splitlines() or b"ro.apex.updatable=" in data:
        raise ValueError("Unexpected original USB or APEX policy")
    vendor = sources.read(BOARD, "vendor", "/default.prop").splitlines()
    if b"ro.vndk.version=30" not in vendor or b"ro.adb.secure=1" not in vendor:
        raise ValueError("Unexpected vendor configuration")
    pro = sources.read(PRO, "vendor", "/build.prop").splitlines()
    if b"ro.apex.updatable=true" not in pro:
        raise ValueError("Unexpected Pro APEX configuration")
    data = vrx_charger.install(fs, sources, data)
    data, debug = vrx_adbd.install(fs, key, data, config)
    fs.write(prop, data.rstrip(b"\n") + b"\nro.apex.updatable=true\n")
    tracking, _ = ring_profile(sources, config)
    fs.write(vrx_tracking.PROFILE, tracking)
    template = fs.volume.inode_at("/system/apex/com.android.vndk.current.apex")
    fs.write("/system/apex/com.android.vndk.v30.apex", sources.source(factory.APEX).read_bytes(), attrs(template))
    result = fs.finish(grow_mib=160)
    result["host_public_key_staged"] = True
    result["early_adb_verified"] = result["root_verified"] = False
    result["early_usb_debug"] = debug
    return result


RECIPES = {"product_b": product, "system_b": system, "system_ext_b": system_ext,
           "vendor_b": vendor, "odm_b": odm}


def publish(work: Path, folder: Path, filename: str) -> None:
    """Keep the previous successful result until its replacement is ready."""
    old = folder.with_name("." + folder.name + "-previous")
    if os.path.lexists(old):
        raise ValueError("Unresolved prior publication: " + str(old))
    if folder.exists():
        factory.folder_chain(folder)
        managed = {"report.json", filename}
        if folder.name == "native" and filename == "libvrx_observation.so":
            managed.update(("libvrx_controller.so", "libvrx_pair_client.so",
                            "vrx-controller", "vrx-camera"))
        if any(not p.is_file() or p.is_symlink() or p.name not in managed
               for p in folder.iterdir()):
            raise ValueError("Unmanaged files in " + str(folder))
        # Windows denies directory renames while an image reader is still
        # closing. Never replace a file in use or remove a pending publication.
        for attempt in range(21):
            try:
                folder.rename(old)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32) or attempt == 20:
                    raise
                time.sleep(0.5)
    try:
        work.rename(folder)
    except BaseException:
        if old.exists():
            old.rename(folder)
        raise
    if old.exists():
        old.rename(work.parent / "previous")


def build_one(target: str, config: dict, base: Path) -> None:
    """Build and validate a single unsigned ext4 development artifact."""
    part = target.removesuffix("_b")
    with tempfile.TemporaryDirectory(dir=base, prefix=".stage-") as temp, Sources() as sources:
        stage = Path(temp)
        system_id = BOARD if part in ("odm", "vendor") else PRO
        fs = Filesystem(stage, sources.image(system_id, part), sources.volume(system_id, part))
        result = RECIPES[target](fs, sources, config)
        result.update(sources.report(), target=target, flash_ready=False, signed=False, device_access=False,
                      stage="ext4_only", board=config["target"])
        dest = stage / "publish"
        dest.mkdir()
        (stage / "candidate.img").rename(dest / (target + ".img"))
        (dest / "report.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        publish(dest, base / target, target + ".img")
        print(target, result["bytes"], "e2fsck=0, unsigned development filesystem", flush=True)


def main() -> None:
    """Run an offline inspection or assemble the requested filesystems."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["inspect", "native", "build", "assembly", "policy"])
    parser.add_argument("images", nargs="*")
    args = parser.parse_args()
    if args.action != "build" and args.images:
        parser.error("partition names require build")
    config = machine()
    base = ROOT / "out" / "engineering"
    base.mkdir(parents=True, exist_ok=True)
    factory.folder_chain(base)
    if args.action == "native":
        from vrx_native import compile_observation
        with tempfile.TemporaryDirectory(dir=base, prefix=".native-") as temp, Sources() as sources:
            name = compile_observation(Path(temp), sources, config)
            from vrx_camera import compile_service as compile_camera_service
            camera_work = Path(temp) / "camera-native"
            camera_work.mkdir()
            camera_data, camera_report = compile_camera_service(camera_work, sources)
            (Path(temp) / "publish" / "vrx-camera").write_bytes(camera_data)
            report_path = Path(temp) / "publish" / "report.json"
            report = json.loads(report_path.read_bytes())
            report["camera_provider"] = camera_report
            report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            publish(Path(temp) / "publish", base / "native", name)
        print("ARM64 hardware components:", base / "native" / name, base / "native" / "libvrx_controller.so",
              base / "native" / "libvrx_pair_client.so", base / "native" / "vrx-controller",
              base / "native" / "vrx-camera")
        return
    if args.action in ("inspect", "assembly", "policy"):
        if args.action == "inspect":
            from vrx_inspect import inspect_board
            with Sources() as sources:
                report = inspect_board(sources, config)
                report.update(sources.report())
            name = "board.json"
        elif args.action == "policy":
            from vrx_assembly import audit_policy
            report = audit_policy(base, config)
            name = "policy.json"
        else:
            from vrx_assembly import inspect_assembly
            report = inspect_assembly(base, config, development_key())
            name = "assembly.json"
        with tempfile.NamedTemporaryFile(dir=base, mode="w", encoding="utf-8", delete=False) as tmp:
            json.dump(report, tmp, indent=2)
        os.replace(tmp.name, base / name)
        print("Offline inspection:", base / name)
        if args.action == "policy" and not report["selinux"]["policy_compiled"]:
            raise SystemExit(f"Strict policy conflicts: {len(report['selinux']['conflicts'])}")
        return
    if any(name not in RECIPES for name in args.images):
        parser.error("Available development targets: " + ", ".join(RECIPES))
    verify_tools()
    for target in dict.fromkeys(args.images or RECIPES):
        build_one(target, config, base)


if __name__ == "__main__":
    main()
