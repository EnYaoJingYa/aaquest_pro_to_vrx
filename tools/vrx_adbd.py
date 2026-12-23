"""Configure and verify authenticated, no-UI root ADB for the debug target."""
from __future__ import annotations

import hashlib
import io
import re
import zipfile

from ext4 import Volume
from vrx_ext4 import attrs, tree
from vrx_sources import PRO, ROOT


BUILD_PROP = "/system/build.prop"
INIT_USB = "/system/etc/init/hw/init.usb.rc"
INIT_USB_CONFIGFS = "/system/etc/init/hw/init.usb.configfs.rc"
POLICY = "/system/etc/selinux/plat_sepolicy.cil"
APEX = "/system/apex/com.android.adbd.apex"
DIAGNOSTIC_RC = "/etc/init/vrx-usb-diagnostic.rc"
SOURCE = ROOT / "src/hardware"
ORIGINAL_ADBD_NEVERALLOW = b"(neverallow adbd domain (process (dyntransition)))\n"
NETWORK_ADB_KEYS = {
    "service.adb.tcp.port",
    "persist.adb.tcp.port",
    "service.adb.listen_addrs",
    "persist.adb.listen_addrs",
    "persist.adb.wifi.enable",
    "persist.adb.tls_server.enable",
}
USB_POLICY = {"authentication": True, "transport": "usb", "shell_target": "root"}
USB_DIAGNOSTIC_RC = (
    b"# Keep authenticated wired ADB after the framework and vendor USB restore.\n"
    b"on boot\n"
    b"    setprop persist.vendor.usb.config adb\n"
    b"    setprop persist.sys.usb.config adb\n"
    b"    setprop sys.usb.config adb\n"
    b"\n"
    b"on property:ro.persistent_properties.ready=true\n"
    b"    setprop persist.vendor.usb.config adb\n"
    b"    setprop persist.sys.usb.config adb\n"
    b"    setprop sys.usb.config adb\n"
    b"\n"
    b"on property:sys.usb.config=none\n"
    b"    setprop persist.vendor.usb.config adb\n"
    b"    setprop persist.sys.usb.config adb\n"
    b"    setprop sys.usb.config adb\n"
    b"\n"
    b"on property:sys.usb.config=mtp\n"
    b"    setprop persist.vendor.usb.config adb\n"
    b"    setprop persist.sys.usb.config adb\n"
    b"    setprop sys.usb.config adb\n"
    b"\n"
 b"on property:sys.usb.config=adb,xrsp\n"
 b"    setprop persist.vendor.usb.config adb\n"
 b"    setprop persist.sys.usb.config adb\n"
 b"    setprop sys.usb.config adb\n"
 b"\n"
    b"on property:sys.usb.config=mtp,adb\n"
    b"    setprop persist.vendor.usb.config adb\n"
    b"    setprop persist.sys.usb.config adb\n"
    b"    setprop sys.usb.config adb\n"
)


def fragment() -> bytes:
    data = (SOURCE / "vrx_adbd.cil").read_bytes()
    if not data.endswith(b"\n") or b"typepermissive su" not in data:
        raise ValueError("Invalid ADB SELinux policy fragment")
    return data


def configure_build_prop(data: bytes) -> bytes:
    """Mark the single debug target userdebug and request root adbd at boot."""
    for name, original, value in (
        ("ro.build.type", "user", "userdebug"),
        ("ro.debuggable", "0", "1"),
    ):
        matches = re.findall(rb"(?m)^" + re.escape(name.encode()) + rb"=(.*)$", data)
        if matches != [original.encode()]:
            raise ValueError("Unexpected original " + name)
        data = re.sub(
            rb"(?m)^" + re.escape(name.encode()) + rb"=.*$",
            f"{name}={value}".encode(),
            data,
        )
    for required in (b"ro.secure=1", b"ro.adb.secure=1", b"persist.sys.usb.config=adb"):
        if data.splitlines().count(required) != 1:
            raise ValueError("Unexpected USB authentication property: " + required.decode())
    if re.search(rb"(?m)^service\.adb\.root=", data):
        raise ValueError("Unexpected pre-existing service.adb.root")
    return data.rstrip(b"\n") + b"\nservice.adb.root=1\n"


def configure_platform_policy(data: bytes) -> bytes:
    """Add only the userdebug adbd root branch omitted by the Pro user policy."""
    rules = fragment()
    for marker in (
        b"(typeattribute vrx_adbd_dyntransition_targets)",
        b"(allow adbd self (process (setcurrent)))",
        b"(allow adbd su (process (dyntransition)))",
        b"(typepermissive su)",
    ):
        if marker in data:
            raise ValueError("ADB SELinux delta already present: " + marker.decode())
    if data.count(ORIGINAL_ADBD_NEVERALLOW) != 1:
        raise ValueError("Unexpected original adbd dyntransition rule")
    return data.replace(ORIGINAL_ADBD_NEVERALLOW, rules)


def install(fs, public_key: bytes, build_prop: bytes, config: dict) -> tuple[bytes, dict]:
    """Stage the policy and return the complete build property text and summary."""
    if config.get("usb") != USB_POLICY:
        raise ValueError("Unsupported debug policy")
    build_prop = configure_build_prop(build_prop)
    policy = configure_platform_policy(fs.original(POLICY))
    fs.write(POLICY, policy)
    summary = {
        "build_type": "userdebug",
        "ro_debuggable": "1",
        "ro_secure": "1",
        "ro_adb_secure": "1",
        "service_adb_root": "1",
        "selinux_adbd_root_delta_sha256": hashlib.sha256(fragment()).hexdigest(),
        "su_permissive_domain": True,
        "global_enforcing_runtime_verified": False,
        "host_public_key_sha256": hashlib.sha256(public_key).hexdigest(),
        "device_verified": False,
    }
    return build_prop, summary


def install_runtime(fs) -> dict:
    """Install the known-good init guard that restores ADB after framework takeover."""
    metadata = attrs(fs.volume.inode_at("/etc/init/qvrd_vndr.rc"))
    fs.write(DIAGNOSTIC_RC, USB_DIAGNOSTIC_RC, metadata)
    return {"path": DIAGNOSTIC_RC, "persistent_transport": "adb",
            "network_adb_enabled": False, "device_verified": False}


def _properties(data: bytes) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for line in data.decode("utf-8", errors="replace").splitlines():
        key, sep, value = line.partition("=")
        if sep and not line.startswith("#"):
            result.setdefault(key, []).append(value)
    return result


def _service_blocks(data: bytes) -> list[list[str]]:
    """Return init service blocks named adbd, including their indented options."""
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for raw in data.decode("utf-8", errors="replace").splitlines():
        text = raw.strip()
        if not text or text.startswith("#"):
            continue
        if raw[:1].isspace():
            if current is not None:
                current.append(text)
            continue
        if current is not None:
            blocks.append(current)
            current = None
        if re.match(r"^service\s+adbd(?:\s|$)", text):
            current = [text]
    if current is not None:
        blocks.append(current)
    return blocks


def _expect_single(line: str, options: list[str], required: set[str], label: str) -> None:
    if required.difference(options):
        raise ValueError("Incomplete " + label + " service definition")
    if not line.startswith("service adbd "):
        raise ValueError("Unexpected " + label + " service declaration")


def _check_service(block: list[str], binary: str, required: set[str], label: str) -> None:
    expected = "service adbd " + binary + " --root_seclabel=u:r:su:s0"
    if block[0] != expected:
        raise ValueError("Unexpected " + label + " adbd command")
    options = set(block[1:])
    _expect_single(block[0], list(options), required | {"seclabel u:r:adbd:s0"}, label)


def _scan_service_declarations(fs) -> list[str]:
    found = []
    for part in ("system", "system_ext", "product", "vendor", "odm"):
        for path, inode in tree(fs.volume("", part)):
            if not path.endswith(".rc") or inode.i_mode.value >> 12 != 8:
                continue
            with inode.open() as stream:
                count = len(_service_blocks(stream.read()))
            found.extend([part + path] * count)
    return found


def _check_network_disabled(fs) -> None:
    for part in ("system", "system_ext", "product", "vendor", "odm"):
        for path, inode in tree(fs.volume("", part)):
            if not path.endswith(".prop") or inode.i_mode.value >> 12 != 8:
                continue
            with inode.open() as stream:
                props = _properties(stream.read())
            for key in NETWORK_ADB_KEYS:
                if any(value for value in props.get(key, [])):
                    raise ValueError(f"Network ADB default enabled in {part}{path}: {key}")


def _check_usb_chain(fs) -> None:
    system = _properties(fs.read("", "system", BUILD_PROP))
    vendor = _properties(fs.read("", "vendor", "/default.prop"))
    if system.get("persist.sys.usb.config") != ["adb"]:
        raise ValueError("System USB default is not adb")
    if vendor.get("persist.vendor.usb.config") != ["adb"]:
        raise ValueError("Vendor USB default is not adb")
    fallback = fs.read("", "system", INIT_USB)
    configfs = fs.read("", "system", INIT_USB_CONFIGFS)
    board = fs.read("", "vendor", "/etc/init/hw/init.qcom.usb.rc")
    if (b"on property:sys.usb.config=adb && property:sys.usb.configfs=0" not in fallback
            or fallback.split(b"on property:sys.usb.config=adb && property:sys.usb.configfs=0", 1)[1]
            .split(b"\n\n", 1)[0].count(b"    start adbd\n") != 1):
        raise ValueError("Legacy USB ADB trigger is incomplete")
    if (b"on property:sys.usb.config=adb && property:sys.usb.configfs=1\n    start adbd\n"
            not in configfs):
        raise ValueError("ConfigFS USB ADB trigger is incomplete")
    if board.splitlines().count(b"    setprop sys.usb.config ${persist.vendor.usb.config}") != 1:
        raise ValueError("Board USB default trigger is incomplete")
    if fs.read("", "vendor", DIAGNOSTIC_RC) != USB_DIAGNOSTIC_RC:
        raise ValueError("Runtime USB ADB takeover guard is missing or changed")


def _adbd_apex(fs, sources) -> tuple[list[list[str]], bytes]:
    apex = fs.read("", "system", APEX)
    if apex != sources.read(PRO, "system", APEX):
        raise ValueError("ADBD APEX is not the locked Pro original")
    with zipfile.ZipFile(io.BytesIO(apex)) as archive:
        payload = archive.read("apex_payload.img")
    if len(payload) > 64 << 20:
        raise ValueError("Unexpected ADBD APEX payload size")
    with io.BufferedReader(io.BytesIO(payload)) as stream:
        volume = Volume(stream)
        blocks: list[list[str]] = []
        for path, inode in tree(volume):
            if path.endswith(".rc") and inode.i_mode.value >> 12 == 8:
                with inode.open() as member:
                    blocks.extend(_service_blocks(member.read()))
        binary_inode = volume.inode_at("/bin/adbd")
        if binary_inode.i_mode.value >> 12 != 8 or binary_inode.i_links_count != 1:
            raise ValueError("Unexpected ADBD APEX executable type")
        with binary_inode.open() as member:
            binary = member.read()
    return blocks, binary


def inspect(fs, sources, public_key: bytes, config: dict) -> dict:
    """Verify the offline early-root USB configuration in the built filesystems."""
    if config.get("usb") != USB_POLICY:
        raise ValueError("Unsupported debug policy")
    props = _properties(fs.read("", "system", BUILD_PROP))
    for key, value in (
        ("ro.build.type", "userdebug"),
        ("ro.debuggable", "1"),
        ("ro.secure", "1"),
        ("ro.adb.secure", "1"),
        ("service.adb.root", "1"),
    ):
        if props.get(key) != [value]:
            raise ValueError("Incorrect debug property: " + key)
    for part, path in (
        ("system_ext", "/etc/build.prop"),
        ("product", "/etc/build.prop"),
        ("vendor", "/build.prop"),
        ("odm", "/etc/build.prop"),
    ):
        values = _properties(fs.read("", part, path)).get("persist.sys.usb.config")
        if values not in (None, ["none"]):
            raise ValueError(f"Conflicting USB default in {part}{path}")

    key = fs.read("", "system", "/adb_keys")
    if key != public_key or len(key.splitlines()) != 1:
        raise ValueError("Unexpected ADB development public key")
    metadata = attrs(fs.volume("", "system").inode_at("/adb_keys"))
    if metadata != (0, 0, 0o100640, b"u:object_r:adb_keys_file:s0\0"):
        raise ValueError("Unexpected /adb_keys ownership, mode or label")

    declarations = _scan_service_declarations(fs)
    if declarations != ["system/system/etc/init/hw/init.usb.rc"]:
        raise ValueError("More than one system image adbd service: " + repr(declarations))
    placeholder = _service_blocks(fs.read("", "system", INIT_USB))
    if len(placeholder) != 1:
        raise ValueError("Missing system adbd placeholder")
    _check_service(
        placeholder[0],
        "/system/bin/adbd",
        {"class core", "socket adbd seqpacket 660 system system", "disabled", "updatable"},
        "placeholder",
    )
    try:
        fs.volume("", "system").inode_at("/system/bin/adbd")
    except FileNotFoundError:
        pass
    else:
        raise ValueError("Duplicate /system/bin/adbd executable")

    overrides, binary = _adbd_apex(fs, sources)
    if len(overrides) != 1:
        raise ValueError("Expected one adbd override in the ADBD APEX")
    _check_service(
        overrides[0],
        "/apex/com.android.adbd/bin/adbd",
        {"class core", "socket adbd seqpacket 660 system system", "disabled", "override"},
        "APEX",
    )
    _check_usb_chain(fs)
    _check_network_disabled(fs)
    for part in ("system", "system_ext", "product", "vendor", "odm"):
        for path, inode in tree(fs.volume("", part)):
            if path.rsplit("/", 1)[-1] == "su":
                raise ValueError("Unexpected generic su entry: " + part + path)

    policy = fs.read("", "system", POLICY)
    for rule in fragment().splitlines():
        if rule.startswith(b";"):
            continue
        if policy.count(rule) != 1:
            raise ValueError("Missing or duplicate ADB SELinux rule: " + rule.decode())
    if ORIGINAL_ADBD_NEVERALLOW in policy:
        raise ValueError("Unmodified user policy blocks adbd root")

    return {
        "build_type": "userdebug",
        "properties": {name: props[name][0] for name in (
            "ro.build.type", "ro.debuggable", "ro.secure", "ro.adb.secure", "service.adb.root"
        )},
        "host_public_key_sha256": hashlib.sha256(public_key).hexdigest(),
        "adb_keys_mode": "0640",
        "adb_keys_label": "u:object_r:adb_keys_file:s0",
        "system_service_declaration": "system/system/etc/init/hw/init.usb.rc",
        "effective_service_override": "apex/com.android.adbd/etc/init.rc",
        "effective_service_count": 1,
        "apex_binary": "/bin/adbd",
        "apex_binary_bytes": len(binary),
        "apex_binary_sha256": hashlib.sha256(binary).hexdigest(),
        "root_seclabel": "u:r:su:s0",
        "usb_chain": ["system build.prop adb", "vendor default.prop adb", "ConfigFS and legacy triggers"],
        "network_adb_default": False,
        "generic_su_executable": False,
        "selinux_delta_sha256": hashlib.sha256(fragment()).hexdigest(),
        "su_permissive_domain": True,
        "global_enforcing_runtime_verified": False,
        "root_shell_verified": False,
        "fresh_boot_verified": False,
        "retained_data_reboot_verified": False,
        "device_verified": False,
    }
