"""Locate the receiver endpoints and their AArch64 dependencies in the assembled partitions."""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import io
import re
import xml.etree.ElementTree as ET
import zipfile

from ext4 import Volume
from vrx_abi import needed
from vrx_board_tree import command_wiring
from vrx_sources import BOARD
from vrx_native import CLIENT, COMMAND, NORDIC_ABI, OBSERVER, check_bond_reader, fresh_bond_reader

LEGACY_APPS = {
    "ScHandShankService": "com.shadowcreator.service.handshank",
    "ControllerBridge": "com.kineticsxr.service.nordic.bridge",
}
SEAPP = "/etc/selinux/vendor_seapp_contexts"
CAMERA_GRANT = "/etc/default-permissions/com.shadowcreator.service.handshank.xml"
HW_LABELS = "/etc/selinux/vendor_hwservice_contexts"
OLD_HAL = "vendor.kineticsxr.hardware.nordic"
BOARD_HAL = "vendor.shadowcreator.hardware.nordic"
OLD_FILES = (
    "/etc/init/" + OLD_HAL + "@1.0-service.rc",
    "/etc/vintf/manifest/manifest_" + OLD_HAL + ".xml",
    "/bin/hw/" + OLD_HAL + "@1.0-service",
    *("/" + arch + "/" + name for arch in ("lib", "lib64") for name in (
        "lib_hal_nordic_jni.so", OLD_HAL + "@1.0.so", "hw/" + OLD_HAL + "@1.0-impl.so")),
)


def select_receiver(fs) -> None:
    """Keep the S1154 Shadowcreator receiver and remove the unused Android and KX stack."""
    fs.write(COMMAND, fresh_bond_reader(fs.original(COMMAND)))
    labels = fs.original(SEAPP).splitlines(keepends=True)
    for name, package in LEGACY_APPS.items():
        root = "/app/" + name
        apk = root + "/" + name + ".apk"
        with zipfile.ZipFile(io.BytesIO(fs.original(apk))) as archive:
            manifest = archive.read("AndroidManifest.xml")
            if package.encode() not in manifest and package.encode("utf-16le") not in manifest:
                raise ValueError("Unexpected Nordic APK identity: " + name)
        fs.remove(apk)
        for suffix in (".odex", ".vdex"):
            fs.remove(root + "/oat/arm64/" + name + suffix)
        for suffix in ("/oat/arm64", "/oat", ""):
            fs.remove_empty(root + suffix)
        selected = [line for line in labels if b"name=" + package.encode() in line.split()]
        if len(selected) != 1 or b"domain=vendor_nordic_app" not in selected[0].split():
            raise ValueError("Unexpected controller seapp rule: " + name)
        labels.remove(selected[0])
    grants = ET.fromstring(fs.original(CAMERA_GRANT))
    if len(grants) != 1 or grants[0].get("package") != LEGACY_APPS["ScHandShankService"]:
        raise ValueError("Controller camera grant is no longer exclusive")
    fs.remove(CAMERA_GRANT)
    fs.write(SEAPP, b"".join(labels))
    manifest = ET.fromstring(fs.original(OLD_FILES[1]))
    if len(manifest) != 1 or manifest.findtext("hal/name") != OLD_HAL:
        raise ValueError("Unexpected KineticsXR manifest")
    for path in OLD_FILES:
        fs.remove(path)


def receiver_labels(data: bytes) -> bytes:
    labels = data.splitlines(keepends=True)
    obsolete, = [line for line in labels if line.split()[:1] == [(OLD_HAL + "::INordic").encode()]]
    labels.remove(obsolete)
    return b"".join(labels)


def radio_inventory(fs, entries: set[str], sources) -> dict:
    """Separate static declaration, inode label, possible library providers and actual access."""
    vendor = fs.volume("", "vendor")
    labels = fs.read("", "vendor", SEAPP)
    for path in [CAMERA_GRANT, *OLD_FILES, *("/app/" + name for name in LEGACY_APPS)]:
        try:
            vendor.inode_at(path)
        except FileNotFoundError:
            continue
        raise ValueError("Legacy controller component present: " + path)
    if any(package.encode() in labels for package in LEGACY_APPS.values()):
        raise ValueError("Stale controller application policy")
    cil = fs.read("", "vendor", "/etc/selinux/vendor_sepolicy.cil").decode()
    clients = re.search(r"\(typeattributeset vendor_hal_nordic_client \(([^()]*)\)\)", cil)
    hw_labels = fs.read("", "vendor", HW_LABELS)
    interface = BOARD_HAL + "@1.0"
    if (OLD_HAL.encode() in hw_labels or any(key.startswith(OLD_HAL + "@") for key in entries)
            or interface + "::INordic/default" not in entries
            or not any(line.split() == [(BOARD_HAL + "::INordic").encode(),
                                        b"u:object_r:vendor_hal_nordic_hwservice:s0"]
                       for line in hw_labels.splitlines())):
        raise ValueError("Nordic VINTF or hwservice context mismatch")
    observer = "/bin/" + OBSERVER
    from vrx_controller import PROGRAM
    if not clients or clients[1].split() != ["vrx_controller"]:
        raise ValueError("Unexpected Nordic client attribute")
    command = fs.read("", "vendor", COMMAND)
    if command != fresh_bond_reader(sources.read(BOARD, "vendor", COMMAND)):
        raise ValueError("Unexpected Nordic bond reader in vendor")
    wiring = command_wiring(sources, command)
    from vrx_controller import LIBRARIES
    controller_library = fs.read("", "vendor", LIBRARIES[0])
    if (wiring["directory"].encode() + b"\0" not in controller_library
            or wiring["node"].encode() + b"\0" not in controller_library):
        raise ValueError("Controller library does not contain the selected Nordic wiring")
    roots = [PROGRAM, observer, CLIENT, COMMAND]
    for path, digest in NORDIC_ABI.items():
        if hashlib.sha256(fs.read("", "vendor", path)).hexdigest() != digest:
            raise ValueError("Installed Nordic ABI differs from the reader: " + path)
    name = interface + "-service"
    path = "/bin/hw/" + name
    rc = fs.read("", "vendor", "/etc/init/" + name + ".rc").decode()
    match = re.search(r"(?m)^service (\S+) /vendor" + re.escape(path) + r"\s*$", rc)
    if not match:
        raise ValueError("Unexpected Nordic service declaration")
    label = dict(vendor.inode_at(path).xattrs)["security.selinux"].decode().split(":")[2]
    transitions = re.findall(r"\(typetransition init_30_0 " + re.escape(label) + r" process (\w+)\)", cil)
    if label != "vendor_hal_nordic_default_exec" or transitions != ["vendor_hal_nordic_default"]:
        raise ValueError("Unexpected Nordic startup domain")
    services = {"shadowcreator": {
        "init_name": match[1], "binary": path, "file_type": label, "manifest_default": True,
        "direct_init_transitions_in_vendor_cil": transitions,
    }}
    roots.append(path)

    with ExitStack() as stack:
        folders = [("vendor", vendor, "/lib64"), ("vendor", vendor, "/lib64/hw"),
                   ("odm", fs.volume("", "odm"), "/lib64")]
        for apex, directory in (("com.android.vndk.v30", "/lib64"), ("com.android.runtime", "/lib64/bionic")):
            package = fs.read("", "system", "/system/apex/" + apex + ".apex")
            with zipfile.ZipFile(io.BytesIO(package)) as archive:
                stream = stack.enter_context(io.BufferedReader(io.BytesIO(archive.read("apex_payload.img"))))
            folders.append((apex, Volume(stream), directory))
        folders.append(("system", fs.volume("", "system"), "/system/lib64"))
        providers = {}
        for owner, volume, directory in folders:
            try:
                folder = volume.inode_at(directory)
            except FileNotFoundError:
                if owner == "odm":
                    continue  # S1154 ODM has no standalone lib64 directory.
                raise
            for entry, _ in folder.opendir():
                name = entry.name_bytes.decode()
                if name.endswith(".so"):
                    providers.setdefault(name, []).append(owner + ":" + directory + "/" + name)
        dependencies = {}
        queue = list(roots)
        while queue:
            path = queue.pop()
            if path in dependencies:
                continue
            deps = needed(fs.read("", "vendor", path))
            dependencies[path] = deps
            for lib in deps:
                for candidate in providers.get(lib, []):
                    if candidate.startswith("vendor:"):
                        queue.append(candidate.split(":", 1)[1])
        required = sorted({name for deps in dependencies.values() for name in deps})
        observer_binary = fs.read("", "vendor", observer)
        if (b"hal_nordic_client_get_memory\0" not in observer_binary
                or b"--samples\0" not in observer_binary):
            raise ValueError("Nordic observer missing client or sample diagnostic entry")
        client = fs.read("", "vendor", CLIENT)
        if (b"hal_nordic_client_get_memory\0" not in client or
                b"hal_nordic_client_set_vibration\0" not in client):
            raise ValueError("Nordic client ABI missing required entry")
        return {
            "bond_reader": check_bond_reader(command),
            "selected_wiring": wiring,
            "controller_library_wiring_verified": True,
            "services": services, "observer": observer, "observer_samples": True,
            "excluded_vendor_apps": list(LEGACY_APPS),
            "explicit_client_members": clients[1].split() if clients else [],
            "vendor_needed": dependencies,
            "candidate_providers": {name: providers.get(name, []) for name in required},
            "no_candidate": [name for name in required if name not in providers],
            "named_runtime_libraries": {name: providers.get(name, []) for name in (
                "libnordic_command.so", "libkxcontroller.so", "libqvrservice_client.qti.so",
                "libqvrcamera_client.qti.so")},
            "scope": "vendor ELF dependencies only; directory entries do not establish linker visibility",
            "device_access_verified": False, "binding_verified": False,
        }
