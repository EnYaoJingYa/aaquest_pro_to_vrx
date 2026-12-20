"""Build final SYSTEM_EXT init, declarations and hardware properties from source."""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE.parent / "native_services"), str(ROOT / "toolchain/local/python-ext4")]
from build_system_ext_native import member, sha_file, verify

PINS = {
    "etc/selinux/system_ext_sepolicy.cil": "dc9fd9cccbae99fff77051abae6e53adcc91c36e7b08064a8a667849f90e1d91",
    "etc/selinux/system_ext_sepolicy_and_mapping.sha256": "50c6557e53d86915a305c90f160f2054a3604c9403fb5112a899b986df6a8857",
    "etc/init/mrsystemservice.rc": "4e918b37b4ff88b4cc835a697fb5e37be64c00572cd141c43435a1b2dbbc2d1f",
    "etc/init/trackingservice.rc": "9cbf9737e48aadfe9eb2260fed241907a1bf02931f2064f4ba30006337c7e3e7",
    "etc/selinux/system_ext_mac_permissions.xml": "370cb95e0b93a63625f9b88cea9f4bdc2b4deb2b7564cb95b54040fc41953365",
    "etc/selinux/system_ext_file_contexts": "ad5d121ee595308e7215a7ce0b6dfce7f98fe7c9a176f09a5b3ac7ab2637c587",
    "etc/selinux/system_ext_seapp_contexts": "a3b8566421dfb797f59be657b5256b39c3eaee4c09a627f941383302f37a61c3",
    "etc/selinux/system_ext_property_contexts": "a056dece71299301c365c699d6db425bde8549afc5d709f18228832c8b2ddc36",
    "bin/wm": "fdf876c3a68a97ba2cff48a26189c6fdb197acb4b72b917cc16ae90f2a304a4d",
    "etc/build.prop": "974fad065c1132935a6d452538e9464a6134386e6d934e416a6e0e3e49bbbbf7",
    "etc/init/vrx-controller-scaffold.rc": "174a812ab6b993fe0defd2a278f623551e72c973fa7581402447cce893ad40ad",
    "etc/init/vrx-usb-diagnostic.rc": "640c7cc491e9972f645f421634ad7f065c101364efd3a60a511f70793670dc57",
    "etc/init/vrx-qxr-bootstrap.rc": "9b49ffd7a13205a94a2d12879693c39a43050816112faa81541c8aed6e9bd2c4",
    "etc/init/wifitelemetry.rc": "a573d9721c45ceb926de374be0dd212a94d4cf06b12b56c9aec76df45a45c261",
    "etc/init/vendor.oculus.hardware.composer-service.rc": "f86dd9328c37f8561521657e39ad359743a5fc9c1efcedc7b6f819e37ed0aa6b",
    "etc/init/perfstream.rc": "a5cfe92794fcea604431c4ba0a2e9ca518ca53514364f595ff7cd42355d05601",
    "etc/permissions/vrx_hardware_features.xml": "d4e928003c61669a1aba4bac4c30d11dec6d05c31850bd4b559c21f739275d9c",
    "etc/selinux/system_ext_service_contexts": "d48faae17ce93df15116de5c312c0ad5d210c4f2636a2b4a8929150d3e755e82",
    "etc/selinux/system_ext_hwservice_contexts": "e9611284e771add5d1264512954b093a44b0f18f2051be8ac985936218669338",
}

# The isolated SDK namespace superseded the initial LD_LIBRARY_PATH setting.
QXR = b"""service vrx-qxr-bootstrap /system_ext/bin/vrx-qxr-bootstrap --serve
    class main
    user system
    group system
    restart_period 8

service vrx-qxr-camera-check /system_ext/bin/vrx-qxr-camera-check
    class late_start
    user system
    group system camera graphics
    disabled
    oneshot
    timeout_period 25

on property:sys.boot_completed=1 && property:debug.vrx.qxr_camera_check=1
    start vrx-qxr-camera-check
"""

# V234 and V302. These are declarations inside the offline filesystem.
USB = b"""on boot
    setprop persist.vendor.usb.config adb
    setprop persist.sys.usb.config adb
    setprop sys.usb.config adb

on property:ro.persistent_properties.ready=true
    setprop persist.vendor.usb.config adb
    setprop persist.sys.usb.config adb

on property:sys.usb.state=mtp && property:sys.usb.config=mtp && property:sys.usb.configfs=1
    setprop sys.vrx.usb_rebind 1
    setprop sys.usb.config none

on property:sys.usb.state=none && property:sys.usb.config=none && property:sys.vrx.usb_rebind=1
    setprop sys.vrx.usb_rebind 0
    setprop sys.usb.config adb

on property:sys.usb.state=adb && property:sys.vrx.usb_rebind=1
    setprop sys.vrx.usb_rebind 0
"""
XRSP = (
    b"\n"
    b"# V302: VRX has no adb,xrsp composition. Prevent Quest Link from\n"
    b"# replacing the working wired ADB gadget after system startup.\n"
    b"on property:persist.ovr.usb.xrsp_enabled=1\n"
    b"    setprop persist.ovr.usb.xrsp_enabled 0\n"
    b"\n"
    b"on property:sys.usb.config=adb,xrsp && property:sys.usb.configfs=1\n"
    b"    setprop persist.ovr.usb.xrsp_enabled 0\n"
    b"    setprop persist.vendor.usb.config adb\n"
    b"    setprop persist.sys.usb.config adb\n"
    b"    setprop sys.vrx.usb_rebind 1\n"
    b"    setprop sys.usb.config none\n"
)
RULE = b"""
# Lenovo VRX 1154: reacquire the thermal service in the client only.
on property:sys.boot_completed=1 && property:init.svc.android.thermal-hal=running \\
        && property:ro.product.vendor.device=kona && property:ro.product.vendor.manufacturer=Lenovo \\
        && property:ro.product.vendor.model=VRX \\
        && property:ro.vendor.build.fingerprint=Lenovo/kona:11/RKQ1.231213.001/1154:user/release-keys
    restart perfstream
"""
CACHE_INIT = (
    b"\non post-fs-data\n"
    b"    mkdir /data/misc/vrx_controller 0770 system system\n"
    b"    restorecon_recursive /data/misc/vrx_controller\n"
)
FLAG = "persist.device_config.oculus_shared_os_services.mros_enable_strata_composer"
TRIGGER = f"property:{FLAG}=true".encode("ascii")
GUARD = (
    b' && property:ro.product.vendor.device=seacliff'
    b' && property:ro.product.vendor.manufacturer=Oculus'
    b' && "property:ro.product.vendor.model=Quest Pro"'
)


SERVICE = (
    b"com.qualcomm.qti.xrbootstrap.XRBootStrapService u:object_r:vrx_qxr_bootstrap_service:s0\n"
    b"vrx.hardware.imutemperature.IImuTemperature/default u:object_r:vrx_ssc_imu_temperature_service:s0\n"
)
HWSERVICE = (
    b"vendor.oculus.hardware.sensors_java::IPowerstate u:object_r:vrx_powerstate_hwservice:s0\n"
    b"vendor.oculus.hardware.devicecert::IDeviceCert u:object_r:hal_oculus_devicecert_hwservice:s0\n"
    b"vendor.oculus.hardware.sensors::IControllerProvider u:object_r:hal_oculus_sensors_hwservice:s0\n"
    b"vendor.oculus.hardware.sensors::IIad u:object_r:vrx_meta_iad_hwservice:s0\n"
)


def replace(data: bytes, before: bytes, after: bytes, count: int = 1) -> bytes:
    """Reject a missing or ambiguous edit site."""
    if data.count(before) != count:
        raise ValueError(f"Unexpected edit count for {before!r}")
    return data.replace(before, after)


def expect(data: bytes, pin: str) -> bytes:
    """Check historical boundaries before applying later changes."""
    if sha256(data).hexdigest() != pin:
        raise ValueError(f"Wrong intermediate identity, expected {pin}")
    return data


def properties(stock: bytes) -> bytes:
    """Replay USB defaults, V290's fixed-width edit, V331 properties and V365 identity."""
    data = replace(stock, b"\npersist.sys.usb.config=none\n", b"\npersist.sys.usb.config=adb\n")
    expect(data, "9b6c1ca0b86c02c2502952d3227c71d0ee3bdd8e3d258ddff4ccede346334375")
    key = b"persist.sys.usb.config=adb\n"
    data = replace(data, key, key + b"ro.boot.adb=1\n")
    marker = b"# Auto-added by post_process_props.py"
    data = replace(data, marker, b"persist.ovr.disable_nuxota=1".ljust(len(marker)))
    lines = data.decode("ascii").splitlines()
    if lines and lines[-1]:
        lines.append("")
    lines.extend([
        "# VRX Quest V331 bundle identity and native split-eye charger layout",
        "ro.vrx.rom.version=V365-FULL-FLASH-CANDIDATE",
        "ro.charger.draw_split_screen=1",
        "ro.minui.default_rotation=ROTATION_NONE",
    ])
    return ("\n".join(lines) + "\n").encode("ascii")


def hardware(product: Path, vendor: Path) -> bytes:
    """Reproduce the V288 hardware exclusions from the archived V287 feature delta."""
    root = ET.Element("permissions")
    for feature in ("oculus.hardware.vr.eyetracking", "oculus.hardware.vr.facetracking"):
        decl = ET.fromstring(member(product, f"/etc/permissions/{feature}.xml"))
        if [n.get("name") for n in decl.findall("feature")] != [feature]:
            raise ValueError("Unexpected stock tracking declaration")
        ET.SubElement(root, "unavailable-feature", name=feature)
    xml = member(vendor, "/etc/permissions/noRil/apq_excluded_telephony_features.xml")
    expect(xml, "595375dd683858309fb3f1813524f62a5fa1161a9dea1f770cff81aec2d16129")
    excluded = {n.attrib["name"] for n in ET.fromstring(xml).findall("unavailable-feature")}
    radio = {"android.hardware.telephony" + s for s in ("", ".cdma", ".gsm", ".ims")}
    if not radio <= excluded:
        raise ValueError("Unexpected telephony declarations")
    for feature in sorted(radio | {"oculus.software.camera.line_frequency_detection"}):
        ET.SubElement(root, "unavailable-feature", name=feature)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def inputs() -> dict[str, Path]:
    """Authenticate the four locked factory partitions."""
    rows = json.loads((ROOT / "manifests/local-inputs.lock.json").read_text("utf-8"))["items"]
    images = {}
    for key in ("quest_pro_v74/partitions/quest_system", "quest_pro_v74/partitions/quest_system_ext",
                "quest_pro_v74/partitions/quest_product", "vrx_1154/partitions/vrx_vendor_b"):
        path = ROOT / "inputs" / (key + ".img")
        row, = [item for item in rows if ROOT / item["path"] == path]
        if path.stat().st_size != row["bytes"] or not path.resolve().is_relative_to(ROOT / "inputs"):
            raise ValueError(f"Unexpected input: {key}")
        verify(path, row["sha256"])
        images[path.stem] = path
    return images


def dsp_service(stock: bytes, *, tracking: bool) -> bytes:
    """Rebuild the MR and V262 tracking DSP deployments with their original module order."""
    name = "trackingservice" if tracking else "mrsystemservice"
    directory = "/data/misc/vrx_tracking_dsp" if tracking else "/data/misc/mrsystemservice/dsp"
    search = f"{directory};/vendor/lib/rfsa/adsp;/vendor/lib/rfsa/dsp;/vendor/dsp;/dsp"
    marker = f"service {name} /system_ext/bin/{name}\n".encode()
    env = f"    setenv ADSP_LIBRARY_PATH {search}\n    setenv DSP_LIBRARY_PATH {search}\n".encode()
    rc = replace(stock, marker, marker + env)
    runtime = ["libc++.so.1", "libc++abi.so.1"]
    modules = ["libdfs_skel.so", "libboltCvp_skel.so"]
    order = list(reversed(modules)) + runtime if tracking else runtime + modules
    actions = ["", "on post-fs-data", f"    mkdir {directory} 0750 root system"]
    for lib in ["libhexagon_skel.so", *order]:
        dest = f"{directory}/{lib}"
        actions.extend([f"    copy /odm/lib/rfsa/adsp/{lib} {dest}", f"    chown root system {dest}",
                        f"    chmod 0640 {dest}"])
    actions.append(f"    restorecon_recursive {directory}")
    if tracking:
        rc = rc.rstrip() + b"\n"
    else:
        actions.extend(["", "on property:sys.boot_completed=1",
                        "    setprop persist.bolt.unsigned_pd true", "    restart mrsystemservice"])
    return rc + ("\n".join(actions) + "\n").encode()


def cpuset(name: str) -> bytes:
    """Create an init stanza for the VRX foreground CPU mask."""
    path = f"/dev/cpuset/{name}"
    return (f"on early-boot\n    mkdir {path} 0755 root system\n"
            f"    write {path}/mems 0\n    write {path}/cpus 0-7\n"
            f"    chown system system {path}/tasks\n    chmod 0660 {path}/tasks\n\n").encode()


def tracker(stock: bytes) -> bytes:
    """Apply V263 scheduling, V267 object tracking and V268 mount rules in sequence."""
    rc = dsp_service(stock, tracking=True)
    rc = cpuset("syncboss_events") + replace(rc, b"    task_profiles trackingPolicy\n",
                                               b"    task_profiles HighPerformance ProcessCapacityHigh\n")
    expect(rc, "d9d45a3ada49976972dacdbbff09e111c5b5f5152f6a44d9c129959fb5c7d8cf")
    rc = cpuset("object_tracking") + rc
    expect(rc, "d061b1fcb923ab123bb54e63e37e1048730323d83bb37f88c8c310c8b0082c3f")
    marker = b"    class late_start\n"
    return replace(rc, marker, marker + b"    disabled\n") + b"""
on property:sys.hmt.mounted=1
    start trackingservice

# Keep a live tracker through short unmounts so it can release its own streams.
# Only cancel an already dead process's restart while the headset is off.
on property:init.svc.trackingservice=restarting && property:sys.hmt.mounted=0
    stop trackingservice

# Only init owns the per-boot budget. Consume before the service changes state.
on boot
    setprop sys.vrx.tracking_budget ready

on property:sys.vrx.tracking_recovery=1 && property:sys.vrx.tracking_budget=ready && property:sys.hmt.mounted=1 && property:init.svc.trackingservice=running
    setprop sys.vrx.tracking_budget spent
    setprop sys.vrx.tracking_recovery 0
    restart trackingservice

on property:sys.hmt.mounted=0
    setprop sys.vrx.tracking_recovery 0

on property:init.svc.trackingservice=stopped
    setprop sys.vrx.tracking_recovery 0

on property:init.svc.trackingservice=restarting
    setprop sys.vrx.tracking_recovery 0
"""


def gateway_signer(data: bytes) -> bytes:
    """V296 and V299 bind the v2 package to the local runtime public certificate."""
    cert = ROOT / "inputs/device/rom_runtime_dev_keys/container.x509.pem"
    payload = "".join(line.strip() for line in cert.read_text("ascii").splitlines()
                      if not line.startswith("-----"))
    der = base64.b64decode(payload, validate=True)
    expect(der, "5726b48ac90e648dc0ca06de9a098367d80c68d8f0cebe7acc97b0692dd92767")
    signer = (f'<signer signature="{der.hex()}"><package name="local.vrx.posegateway.v2">'
              '<seinfo value="vrx_pose_gateway"/></package></signer>').encode("ascii")
    return replace(data, b"</policy>", signer + b"</policy>")


def file_contexts(data: bytes) -> bytes:
    """Preserve declaration order from the power HAL through V309."""
    entries = [
        ("bin/vrx-powerstate-hal", "vrx_powerstate_hal_exec"),
        ("bin/vrx-qxr-bootstrap", "vrx_qxr_client_exec"),
        ("bin/vrx-qxr-camera-check", "vrx_qxr_client_exec"),
        ("lib64/vrx_qxr(/.*)?", "system_lib_file"),
        ("bin/vrx-devicecert-unavailable", "vrx_devicecert_unavailable_exec"),
        ("etc/init/vrx-devicecert-unavailable.rc", "system_file"),
        ("bin/vrx-controller-scaffold", "vrx_controller_scaffold_exec"),
        ("etc/init/vrx-controller-scaffold.rc", "system_file"),
        ("bin/vrx-meta-imu-service", "vrx_meta_imu_hal_exec"),
        (r"etc/vrx-meta-imu\.profile", "vrx_meta_imu_profile"),
        ("bin/vrx-meta-camera-service", "vrx_meta_camera_hal_exec"),
        (r"etc/vrx-meta-camera\.profile", "vrx_meta_camera_profile"),
        ("bin/vrx-meta-iad-service", "vrx_meta_iad_hal_exec"),
        ("/data/misc/vrx_tracking_dsp(/.*)?", "vrx_tracking_dsp_file"),
        ("/dev/cvp", "vrx_cvp_device"),
        ("bin/vrx-charger", "charger_exec"),
        ("/data/misc/vrx_controller(/.*)?", "vrx_controller_cache_file"),
    ]
    result = data.rstrip() + b"\n"
    for path, label in entries:
        if not path.startswith("/"):
            path = "/system_ext/" + path
        result += f"{path} u:object_r:{label}:s0\n".encode()
    return result


POLICY_ORDER = (
    "xrcb_rom", "powerstate_hal", "mount_property", "tracking_monitor", "qxr_bootstrap", "meta_dsp_access",
    "meta_dsp_property", "native_camera_validation", "devicecert_unavailable", "controller_unavailable",
    "hws_registration_policy", "controller_nordic_query", "meta_imu_service", "meta_camera_service",
    "tracking_clients_v244", "meta_iad_service", "nordic_source_v246", "nordic_allocator_v247",
    "tracking_dsp_v262", "world_v274", "imu_mount_v284", "pose_gateway_policy_v296", "controller_head_aidl_v297",
    "controller_mls_trust_v301", "controller_identity_cache", "quest_host_injection_policy_v327",
    "complete_temp_formal_v332", "selinux_service_find_v338", "color_passthrough_v357", "four_log_fixes_v362",
)


def cvp_policy(images: dict[str, Path]) -> bytes:
    """Reproduce V274's node-specific CVP policy using both factory rule sets."""
    lines = ["(type vrx_cvp_device)", "(roletype object_r vrx_cvp_device)",
             "(typeattributeset dev_type (vrx_cvp_device))"]
    for image, path, count in (
        ("quest_system", "/system/etc/selinux/plat_sepolicy.cil", 4),
        ("vrx_vendor_b", "/etc/selinux/vendor_sepolicy.cil", 11),
    ):
        policy = member(images[image], path).decode()
        rules = [line for line in policy.splitlines()
                 if re.match(r"^\(allow \S+ video_device(?:_30_0)? \(chr_file ", line)]
        if len(rules) != count:
            raise ValueError("Unexpected factory video_device policy")
        lines.extend(re.sub(r" video_device(?:_30_0)? ", " vrx_cvp_device ", line) for line in rules)
    for client in ("mrsystemservice", "trackingserver"):
        lines.append(f"(allow {client} vrx_cvp_device (chr_file (open read write getattr ioctl map)))")
    return "\n".join(lines).encode()


def policies(images: dict[str, Path]) -> dict[str, bytes]:
    """Apply the ordered source fragments and recompute the platform mapping digest."""
    path = "etc/selinux/system_ext_sepolicy.cil"
    digest = "etc/selinux/system_ext_sepolicy_and_mapping.sha256"
    source = images["quest_system_ext"]
    policy = member(source, "/" + path)
    mapping = member(source, "/etc/selinux/mapping/32.0.cil")
    if member(source, "/" + digest).strip() != sha256(policy + mapping).hexdigest().encode():
        raise ValueError("Mismatched stock policy and mapping")
    policy = policy.rstrip()
    # V284 and native camera validation append one line. Preserve both
    # separators around the IMU fragment in the combined service policy.
    gaps = {"native_camera_validation": b"\n", "imu_mount_v284": b"\n", "meta_imu_service": b"\n\n\n\n"}
    for name in POLICY_ORDER:
        if name == "world_v274":
            fragment = cvp_policy(images)
        else:
            fragment = (HERE / "policy" / f"vrx_{name}.cil").read_bytes().strip()
        policy += gaps.get(name, b"\n\n") + fragment
    policy += b"\n"
    return {path: policy, digest: sha256(policy + mapping).hexdigest().encode() + b"\n"}


def assemble(images: dict[str, Path]) -> dict[str, bytes]:
    """Generate the init scripts, properties, permissions and service maps."""
    def stock(path: str) -> bytes:
        return member(images["quest_system_ext"], "/" + path)

    expect(QXR, "b7cc5a2417fe5f79f00214f3ca929f85fcd265e8c0297272f223a6fb2b945dc6")
    expect(USB, "9bb4d7f0c9ec714f182d79f6bc97f6809187ab8f20838113ff7aeae0e61a6435")
    cmd = b"service vrx-qxr-camera-check /system_ext/bin/vrx-qxr-camera-check"
    composer = "etc/init/vendor.oculus.hardware.composer-service.rc"
    key = b"    setprop ro.surface_flinger.has_writeback_dpu_cac "
    init = replace(stock(composer), key + b"1", key + b"0")
    expect(init, "4302a84149ca59d880af9de87be15ef5e25c1a2a1350e7f58ab488ab2c596cd0")
    period = b"    restart_period 1800\n"
    service = "etc/selinux/system_ext_service_contexts"
    hwservice = "etc/selinux/system_ext_hwservice_contexts"
    seapp = "etc/selinux/system_ext_seapp_contexts"
    props = "etc/selinux/system_ext_property_contexts"
    files = "etc/selinux/system_ext_file_contexts"
    mac = "etc/selinux/system_ext_mac_permissions.xml"
    return {
        **policies(images),
        "etc/init/mrsystemservice.rc": dsp_service(stock("etc/init/mrsystemservice.rc"), tracking=False),
        "etc/init/trackingservice.rc": tracker(stock("etc/init/trackingservice.rc")),
        files: file_contexts(stock(files)),
        mac: gateway_signer(stock(mac)),
        seapp: (stock(seapp).rstrip() + b"\nuser=_app seinfo=platform name=com.qualcomm.qti.xrcb "
                b"isPrivApp=true domain=vendor_xrcb_app type=app_data_file levelFrom=all\n"
                b"user=_app seinfo=vrx_pose_gateway name=local.vrx.posegateway.v2 "
                b"domain=vrx_pose_gateway_app type=app_data_file levelFrom=all\n"),
        props: (stock(props).rstrip() + b"\nsys.vrx.head_mounted u:object_r:vrx_head_mount_prop:s0 exact bool\n"
                b"sys.vrx.tracking_budget u:object_r:vrx_tracking_budget_prop:s0 exact string\n"
                b"sys.vrx.tracking_recovery u:object_r:vrx_tracking_recovery_prop:s0 exact bool\n"
                b"persist.debug_sctrlloglevel u:object_r:vendor_public_vendor_default_prop:s0 exact string\n"),
        "bin/wm": (HERE / "vrx_wm.sh").read_bytes(),
        "etc/build.prop": properties(stock("etc/build.prop")),
        "etc/init/vrx-controller-scaffold.rc": (HERE / "vrx_controller_unavailable.rc").read_bytes().rstrip() + CACHE_INIT,
        "etc/init/vrx-usb-diagnostic.rc": USB.rstrip() + XRSP + b"\n",
        "etc/init/vrx-qxr-bootstrap.rc": replace(QXR, cmd + b"\n", cmd + b" --native-configuration\n"),
        "etc/init/wifitelemetry.rc": replace(stock("etc/init/wifitelemetry.rc"), period,
                                             b"    capabilities NET_ADMIN\n" + period),
        composer: replace(init, TRIGGER + b"\n", TRIGGER + GUARD + b"\n", 2),
        "etc/init/perfstream.rc": stock("etc/init/perfstream.rc") + RULE,
        "etc/permissions/vrx_hardware_features.xml": hardware(images["quest_product"], images["vrx_vendor_b"]),
        service: stock(service).rstrip() + b"\n" + SERVICE,
        hwservice: stock(hwservice).rstrip() + b"\n" + HWSERVICE,
    }


def main() -> int:
    """Publish only verified final members in a new output directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    output = parser.parse_args().output_dir.resolve()
    if output.exists() or not output.is_relative_to(ROOT / "out"):
        raise ValueError("Choose a fresh output directory under out/")
    data = assemble(inputs())
    if data.keys() != PINS.keys():
        raise ValueError("Wrong member set")
    members = {p: {"bytes": len(v), "sha256": sha256(v).hexdigest()} for p, v in data.items()}
    failed = {p: r for p, r in members.items() if r["sha256"] != PINS[p]}
    if failed:
        raise ValueError(f"Configuration mismatch: {failed}")
    output.mkdir(parents=True)
    for path, buf in data.items():
        dest = output / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(buf)
    receipt = {
        "scope": "SYSTEM_EXT_B configuration members only",
        "sources": {p.relative_to(HERE).as_posix(): sha_file(p) for p in sorted(HERE.rglob("*"))
                    if p.suffix in (".py", ".cil", ".rc", ".sh")},
        "members": members,
    }
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {len(data)} members: {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
