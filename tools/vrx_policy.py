"""Carry the board's public type mappings without importing the old framework policy."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import struct
import tempfile
import zipfile

from ext4 import Volume

from vrx_policy_api import parse_types
from vrx_policy_api import BASE, COUNTS, CURRENT_MAP, MAPPING, PUBLIC, VERSION, board_api
from vrx_sources import BOARD, PRO
import vrx_tracking

PRECOMPILED = BASE + "precompiled_sepolicy"
POLICY_CACHE_SCHEMA = 1
POLICY_CACHE = Path(__file__).resolve().parents[1] / "out" / "engineering" / ".cache" / "policy"
HARDWARE_SOURCE = Path(__file__).resolve().parents[1] / "src" / "hardware"
IMPLEMENTATION_SOURCES = ("vrx_policy.py", "vrx_guest.py")


def remove_board_cache(fs, sources) -> None:
    """The compiled ODM policy belongs to a different platform and must not be reused."""
    for name, part, prefix in (("plat", "system", "/system"), ("system_ext", "system_ext", "")):
        suffix = name + "_sepolicy_and_mapping.sha256"
        if fs.original(PRECOMPILED + "." + suffix) == sources.read(PRO, part, prefix + BASE + suffix):
            raise ValueError("Board policy cache assumptions changed")
    for name in ("plat", "system_ext", "product"):
        fs.remove(PRECOMPILED + "." + name + "_sepolicy_and_mapping.sha256")
    fs.remove(PRECOMPILED)


PROPERTY_OWNERS = {
    "persist.vendor.nordic.": "vendor_nordic_prop",
    "persist.vendor.biometricsface.pr": "vendor_face3d_producer_prop",
}


def property_owners(policy: bytes, contexts: bytes, *, installed: bool) -> dict:
    """Reconcile the two S1154 vendor properties missing an owner in the Pro schema."""
    labels = {}
    for line in contexts.decode().splitlines():
        columns = line.split()
        if len(columns) >= 2 and not columns[0].startswith("#"):
            labels.setdefault(columns[1], []).append(columns[0])

    def members(attribute):
        lines = re.findall(r"(?m)^\(typeattributeset " + attribute + r" \(([^()]+)\)\)$", policy.decode())
        return {name for line in lines for name in line.split()}

    types = set(re.findall(rb"(?m)^\(type (\w+)\)$", policy))
    all_types = members("property_type")
    vendor_types = members("vendor_property_type")
    system_types = members("system_property_type")
    for prefix, name in PROPERTY_OWNERS.items():
        if (labels.get("u:object_r:" + name + ":s0") != [prefix] or name.encode() not in types
                or name not in all_types or name in system_types or (name in vendor_types) != installed):
            raise ValueError("Unexpected board property ownership: " + name)
    return dict(PROPERTY_OWNERS)


# The public API file declares the types. S1154 system_ext and product originally
# assign these attributes; their Quest replacements know none of the six types.
PUBLIC_PROPERTIES = {
    "system_public_property_type": ("vendor_persist_dpm_prop", "vendor_sys_video_prop"),
    "system_restricted_property_type": ("vendor_bt_prop", "vendor_display_notch_prop",
                                        "vendor_persist_camera_prop", "vendor_wlc_prop"),
}
MEDIA_KEYS = ("vendor.sys.media.target.version", "vendor.sys.video.disable.ubwc", "vendor.sys.media.target.qssi")


def board_property_classes(sources, public: bytes) -> bytes:
    """Keep the stock classification of each exported property, without importing app grants."""
    exported = {name for group in PUBLIC_PROPERTIES.values() for name in group}
    assigned = set()
    for partition in COUNTS:
        mapping = parse_types(sources.read(BOARD, partition, MAPPING), partition)
        names = {name for name in mapping if name.endswith("_prop")}
        policy = sources.read(BOARD, partition, BASE + partition + "_sepolicy.cil").decode()

        def members(attribute):
            groups = re.findall(r"(?m)^\(typeattributeset " + attribute + r" \(([^()]+)\)\)$", policy)
            return {name for group in groups for name in group.split()} & names

        if (names & assigned or members("system_property_type") != names or members("vendor_property_type")
                or any(members(key) != (names & set(group)) for key, group in PUBLIC_PROPERTIES.items())):
            raise ValueError("Conflicting property classes: " + partition)
        assigned.update(names)
    if assigned != exported or any(public.splitlines().count(f"(type {name})".encode()) != 1 for name in assigned):
        raise ValueError("Unexpected public property exports")
    return "".join(f"(typeattributeset {key} ({' '.join(group)}))\n" for key, group in
                   {"system_property_type": sorted(exported), **PUBLIC_PROPERTIES}.items()).encode()


def media_contexts(sources, contexts: bytes) -> bytes:
    """Only transfer the three labels for the media settings used by the board."""
    original = sources.read(BOARD, "system_ext", BASE + "system_ext_property_contexts")
    lines = [line for line in original.splitlines() if b":vendor_sys_video_prop:" in line]
    if [line.split() for line in lines] != [[key.encode(), b"u:object_r:vendor_sys_video_prop:s0"]
                                            for key in MEDIA_KEYS]:
        raise ValueError("Unexpected S1154 media property labels")
    if any(key.encode() in contexts for key in MEDIA_KEYS):
        raise ValueError("Existing board media label")
    return contexts.rstrip(b"\n") + b"\n" + b"\n".join(lines) + b"\n"


# The Pro platform has no Lenovo dpmd, automotive CAN bus consumer or
# application-based calibration reader. No domain substitutes for those apps.
OBSOLETE_GRANTS = (
    # Only the receiver owner and stock Nordic HAL access the command slot.
    "(allow system_app_30_0 vendor_nordic_sysfs_node (file (read write getattr open)))",
    # No Lenovo telephony APK or dpmd daemon owns these properties on v74.
    "(allow vendor_qtelephony_30_0 vendor_persist_camera_prop_30_0 (file (read getattr map open)))",
    "(allow vendor_dpmd_30_0 vendor_persist_dpm_prop_30_0 (file (read getattr map open)))",
    # The 30.0 alias also covers shutdown, boot animation and charger state.
    # The board listens for shutdown but must not request it via this grant.
    "(allow vendor_init_30_0 exported_system_prop_30_0 (property_service (set)))",
    "(allow hal_vehicle_default hal_can_bus_hwservice_30_0 (hwservice_manager (find)))",
    *(f"(allow {app}_30_0 vendor_dpmd_30_0 (unix_stream_socket (connectto)))"
      for app in ("gmscore_app", "network_stack")),
    *(f"(allow {app}_30_0 mnt_vendor_file_30_0 (dir (getattr search)))"
      for app in ("system_app", "untrusted_app", "untrusted_app_29")),
)


def retire_grants(policy: bytes) -> bytes:
    """Only narrow S1154 grants. Preserve its assertions, domains and transitions."""
    lines = policy.splitlines(keepends=True)
    remove = {line.encode() for line in OBSOLETE_GRANTS}
    old = b"(typeattributeset vendor_hal_nordic_client (system_app_30_0 vendor_nordic_app))\n"
    if lines.count(old) != 1 or any(lines.count(line + b"\n") != 1 for line in remove):
        raise ValueError("Unexpected board client policy")
    lines[lines.index(old)] = b"(typeattributeset vendor_hal_nordic_client (vrx_controller))\n"
    retired = [line for line in lines if line.startswith(b"(allow vendor_nordic_app ")]
    if len(retired) != 7:
        raise ValueError("Unexpected controller application grants")
    return b"".join(line for line in lines if line not in retired and line.rstrip(b"\n") not in remove)


def install_vendor_policy(fs, sources) -> dict:
    """Preserve board camera isolation and identify the owner of board properties."""
    path = BASE + "vendor_sepolicy.cil"
    data = fs.original(path)
    if data.splitlines().count(b"(typeattributeset hal_camera (hal_camera_default))") != 1:
        raise ValueError("Unexpected S1154 camera implementation")
    # Retain the original receiver for every board camera grant. The wider
    # merged attribute would expose board device nodes to Pro core services.
    narrowed, count = re.subn(rb"(?m)^\(allow hal_camera ", b"(allow hal_camera_default ", data)
    if count != 21:
        raise ValueError("S1154 camera grant set changed")
    # Ownership is derived from the vendor property contexts. No service
    # access permissions or property values are added by this declaration.
    owners = property_owners(data, fs.original(BASE + "vendor_property_contexts"), installed=False)
    declaration = "(typeattributeset vendor_property_type (" + " ".join(owners.values()) + "))\n"
    from vrx_native import SOURCE
    public, api = board_api(sources)
    classes = board_property_classes(sources, public)
    fs.write(PUBLIC, public)
    fs.write(VERSION, sources.read(PRO, "vendor", VERSION))
    props = BASE + "vendor_property_contexts"
    property_contexts = media_contexts(sources, fs.original(props))
    fs.write(props, vrx_tracking.extend_vendor_property_contexts(property_contexts, sources))
    fs.write(path, retire_grants(narrowed).rstrip(b"\n") + b"\n" + declaration.encode() + classes
             + (SOURCE / "vrx_controller.cil").read_bytes()
             + (SOURCE / "vrx_imu.cil").read_bytes()
             + (SOURCE / "vrx_quest_vendor.cil").read_bytes())
    return api


def install_extension_policy(fs, sources) -> None:
    """Retire Pro-only persist grants and label the VRX wake-up service."""
    from vrx_wear import LABEL, PACKAGE, SOURCE
    from vrx_camera import CONTEXTS as CAMERA_CONTEXTS, SOURCE as CAMERA_SOURCE
    from vrx_iad import CIL_SOURCE as IAD_SOURCE, ENDPOINT as IAD_ENDPOINT
    from vrx_iad import EXEC_LABEL as IAD_EXEC_LABEL, LIB_LABEL as IAD_LIB_LABEL
    from vrx_devicecert import CONTEXTS as DEVICECERT_CONTEXTS, SOURCE as DEVICECERT_SOURCE

    path = BASE + "system_ext_sepolicy.cil"
    data = fs.original(path)
    labels = re.findall(rb"(?m)^\(typeattributeset vendor_persist_type \(([^()]+)\)\)$", data)
    if len(labels) != 1 or len(labels[0].split()) != 10:
        raise ValueError("Unexpected Pro persist type set")
    types = set(labels[0].split())
    contexts = sources.read(BOARD, "vendor", BASE + "vendor_file_contexts")
    if any(b":" + label + b":" in contexts for label in types):
        raise ValueError("A Pro persist label is active on the board")
    retained = []
    removed = 0
    for line in data.splitlines(keepends=True):
        match = re.match(rb"^\(allow (\w+) (\w+) \((dir|file) ", line)
        if match and match[1] != b"system_app" and match[2] in types:
            removed += 1
        else:
            retained.append(line)
    if removed != 42:
        raise ValueError("Unexpected Pro persist grants")
    iad_policy = IAD_SOURCE.read_bytes()
    if iad_policy.count(b"(typetransition init vrx_iad_exec process vrx_iad)") != 1:
        raise ValueError("VRX IAD init domain transition is missing")
    fs.write(path, b"".join(retained) + b"\n" +
             (SOURCE / "vrx_wear.cil").read_bytes() +
             (CAMERA_SOURCE / "vrx_camera.cil").read_bytes() +
             iad_policy +
             DEVICECERT_SOURCE.read_bytes())
    additions = {
        "file": [
            (b"/system_ext/bin/vrx-wear", LABEL),
            (b"/system_ext/bin/vrx-iad", IAD_EXEC_LABEL),
            (b"/system_ext/lib64/libiad.so", IAD_LIB_LABEL),
            *[(key, b"u:object_r:" + label + b":s0")
              for key, label in CAMERA_CONTEXTS["file"]],
            *[(key, b"u:object_r:" + label + b":s0")
              for key, label in DEVICECERT_CONTEXTS["file"]],
        ],
        "hwservice": [
            (PACKAGE.encode() + b"::IPowerstate",
             b"u:object_r:vrx_wear_hwservice:s0"),
            (IAD_ENDPOINT.encode(), b"u:object_r:vrx_iad_hwservice:s0"),
            *[(key, b"u:object_r:" + label + b":s0")
              for key, label in CAMERA_CONTEXTS["hwservice"]],
            *[(key, b"u:object_r:" + label + b":s0")
              for key, label in DEVICECERT_CONTEXTS["hwservice"]],
        ],
    }
    for kind, rules in additions.items():
        path = BASE + "system_ext_" + kind + "_contexts"
        data = fs.original(path)
        if kind == "file":
            # These are VRX kernel nodes. Pro's more specific labels select a
            # policy type with no S1154 video-codec grants; retain the board's
            # /dev/video[0-9]+ -> video_device ownership.
            removed = []
            retained_lines = []
            for line in data.splitlines(keepends=True):
                fields = line.split()
                if fields[:2] in (
                        [b"/dev/video32", b"u:object_r:video_codec_device:s0"],
                        [b"/dev/video33", b"u:object_r:video_codec_device:s0"]):
                    removed.append(fields[0])
                else:
                    retained_lines.append(line)
            if removed != [b"/dev/video32", b"/dev/video33"]:
                raise ValueError("Unexpected Pro video node labels")
            data = b"".join(retained_lines)
        for key, label in rules:
            if key in data:
                raise ValueError("Conflicting extension context: " + path)
            data = data.rstrip(b"\n") + b"\n" + key + b" " + label + b"\n"
        fs.write(path, data)


def verify_property_consumers(fs) -> dict:
    """Check the domains and init actions affected by the three removed board grants."""
    for part, prefix, name in (("system", "/system", "plat"), ("system_ext", "", "system_ext"),
                               ("product", "", "product"), ("vendor", "", "vendor"), ("odm", "", "odm")):
        try:
            data = fs.read("", part, prefix + BASE + name + "_seapp_contexts")
        except FileNotFoundError:
            if part in ("product", "odm"):
                continue
            raise
        if re.search(rb"(?:^|\s)domain=vendor_(?:dpmd|qtelephony)(?:\s|$)", data):
            raise ValueError(f"Unexpected S1154 application domain in {part}")
    platform = fs.read("", "system", "/system" + BASE + "plat_property_contexts").decode()
    mapping = fs.read("", "system", "/system" + MAPPING).decode()
    alias = re.findall(r"(?m)^\(typeattributeset exported_system_prop_30_0 \(([^()]+)\)\)$", mapping)
    if alias != ["bootanim_system_prop charger_status_prop exported_system_prop"]:
        raise ValueError("Review vendor_init property mapping")
    labels = {"u:object_r:" + t + ":s0" for t in alias[0].split()}
    keys = {row[0] for line in platform.splitlines() if len(row := line.split()) >= 3
            and row[1] in labels and row[2] == "exact"}
    if keys != {"sys.boot_from_charger_mode", "service.bootanim.exit", "service.bootanim.progress",
                "persist.sys.locale", "persist.sys.timezone", "sys.shutdown.requested"}:
        raise ValueError("Unexpected platform property labels")
    from vrx_ext4 import tree

    listeners = []
    scripts = 0
    for part in ("vendor", "odm"):
        for path, node in tree(fs.volume("", part)):
            if node.i_mode.value >> 12 != 8 or not path.endswith((".rc", ".sh", ".prop")):
                continue
            scripts += 1
            with node.open() as stream:
                text = stream.read().decode("utf-8", errors="replace")
            for line in text.splitlines():
                line = line.split("#", 1)[0].strip()
                match = re.search(r"(?:^|[\s;])(?:/system/bin/)?setprop\s+['\"]?([\w.]+)", line)
                if (match and match[1] in keys) or (path.endswith(".prop") and line.partition("=")[0] in keys):
                    raise ValueError(f"Board script writes a platform property: {part}{path}")
                if line.startswith("on property:sys.shutdown.requested="):
                    listeners.append(part + path)
    if not scripts or not listeners:
        raise ValueError("Missing board shutdown triggers")
    return {"platform_keys": sorted(keys), "board_scripts": scripts, "shutdown_listeners": sorted(listeners),
            "literal_writes": 0, "runtime_writes_checked": False}


def inspect_board_policy(fs, sources, vendor: bytes) -> dict:
    """Match the deployed labels, assertions and narrowed grants to the exact board policy."""
    original = sources.read(BOARD, "vendor", BASE + "vendor_sepolicy.cil")
    public = fs.read("", "vendor", PUBLIC)
    expected, api = board_api(sources)
    if public != expected:
        raise ValueError("Unexpected installed platform public API or S1154 bindings")
    classes = board_property_classes(sources, public)
    if any(vendor.splitlines().count(line) != 1 for line in classes.splitlines()):
        raise ValueError("Missing S1154 property classes")
    contexts = BASE + "vendor_property_contexts"
    expected_contexts = media_contexts(sources, sources.read(BOARD, "vendor", contexts))
    expected_contexts = vrx_tracking.extend_vendor_property_contexts(expected_contexts, sources)
    if fs.read("", "vendor", contexts) != expected_contexts:
        raise ValueError("Unexpected media property labels")
    # Reject collisions in a different partition, including duplicate definitions.
    for part, prefix, name in (("system", "/system", "plat"), ("system_ext", "", "system_ext"),
                               ("product", "", "product"), ("odm", "", "odm")):
        try:
            data = fs.read("", part, prefix + BASE + name + "_property_contexts")
        except FileNotFoundError:
            if part in ("product", "odm"):
                continue
            raise
        if any(line.split() and line.split()[0] in MEDIA_KEYS for line in data.decode().splitlines()):
            raise ValueError("Media property collision: " + part)
    if (b"domain=vendor_nordic_app" in fs.read("", "vendor", BASE + "vendor_seapp_contexts")
            or b"(allow vendor_nordic_app " in vendor
            or b"(typeattributeset vendor_hal_nordic_client (vrx_controller))" not in vendor
            or any(line.encode() in vendor for line in OBSOLETE_GRANTS)):
        raise ValueError("Obsolete board application grant")
    for path in ("/bin/dpmd", "/etc/init/dpmd.rc"):
        try:
            fs.volume("", "system_ext").inode_at(path)
        except FileNotFoundError:
            continue
        raise ValueError("Unexpected board data service: " + path)
    assertions = [line for line in original.splitlines() if line.startswith(b"(neverallow")]
    if len(assertions) != 226 or assertions != [line for line in vendor.splitlines() if line.startswith(b"(neverallow")]:
        raise ValueError("S1154 vendor assertions changed")
    bridge = (HARDWARE_SOURCE / "vrx_quest_vendor.cil").read_bytes().splitlines()
    vendor_lines = vendor.splitlines()
    if any(vendor_lines.count(line) != 1 for line in bridge if line):
        raise ValueError("Missing Quest vendor bridge policy")
    return {"retained_vendor_assertions": len(assertions), "media_keys": MEDIA_KEYS,
            "public_api": api, "property_consumers": verify_property_consumers(fs),
            "classes": PUBLIC_PROPERTIES, "retired_controller_app": True,
            "removed_grants": list(OBSOLETE_GRANTS),
            "quest_vendor_bridge_rules": len([line for line in bridge if line])}


def inspect_mappings(fs, sources) -> dict:
    """Check names and the scope of board grants before compilation."""
    version = fs.read("", "vendor", VERSION).decode().strip()
    if version != "32.0":
        raise ValueError("Vendor policy was not built against the active platform")
    for part, prefix in (("system", "/system"), ("system_ext", "")):
        path = prefix + CURRENT_MAP
        if fs.read("", part, path) != sources.read(PRO, part, path):
            raise ValueError("Unexpected v74 public mapping: " + part)
    for part in COUNTS:
        try:
            fs.volume("", part).inode_at(MAPPING)
        except FileNotFoundError:
            continue
        raise ValueError("Legacy board mapping on a platform partition: " + part)
    vendor = fs.read("", "vendor", BASE + "vendor_sepolicy.cil")
    ext = fs.read("", "system_ext", BASE + "system_ext_sepolicy.cil")
    if (re.search(rb"(?m)^\(allow hal_camera ", vendor)
            or re.search(rb"(?m)^\(allow (?!system_app )\w+ persist_\w*file \((dir|file) ", ext)):
        raise ValueError("Unexpected shared camera or Pro persist grant")
    ext_contexts = fs.read("", "system_ext", BASE + "system_ext_file_contexts")
    if re.search(rb"(?m)^/dev/video3[23]\s", ext_contexts):
        raise ValueError("Pro video node label overrides the S1154 device")
    vendor_contexts = fs.read("", "vendor", BASE + "vendor_file_contexts")
    if b"/dev/video([0-9])+" not in vendor_contexts:
        raise ValueError("Missing S1154 video device context")
    for part in ("odm", "vendor"):
        try:
            fs.volume("", part).inode_at(PRECOMPILED)
        except FileNotFoundError:
            continue
        raise ValueError("Unverified policy cache remains in " + part)
    owners = property_owners(vendor, fs.read("", "vendor", BASE + "vendor_property_contexts"), installed=True)
    board = inspect_board_policy(fs, sources, vendor)
    return {"vendor_version": version, "board_mappings": board["public_api"]["legacy_type_maps"],
            "stock_cache_present": False,
            "board_property_owners": owners, "board_policy": board,
            "init_load_verified": False}


def policy_inputs(fs) -> dict[str, bytes]:
    """Read split policy inputs in Android partition order, including optional policy fragments."""
    files = {}
    for part, names in (
        ("system", ("plat_sepolicy", "mapping/32.0", "mapping/32.0.compat")),
        ("system_ext", ("system_ext_sepolicy", "mapping/32.0", "mapping/32.0.compat")),
        ("product", ("product_sepolicy", "mapping/32.0")),
        ("vendor", ("plat_pub_versioned", "vendor_sepolicy")),
        ("odm", ("odm_sepolicy",)),
    ):
        for name in names:
            path = BASE + name + ".cil"
            try:
                data = fs.read("", part, ("/system" if part == "system" else "") + path)
            except FileNotFoundError:
                if name in ("product_sepolicy", "odm_sepolicy") or name.endswith(".compat") or (
                        part == "product" and name == "mapping/32.0"):
                    continue
                raise
            if not data and not name.endswith(".compat"):
                raise ValueError("Missing policy content: " + name)
            files["/" + part + path] = data
    return files


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _cache_index(compiler: bytes, runtime: dict[str, bytes], cil: dict[str, bytes],
                 argv: list[str], *, audit: bool, header: bytes, init: bytes) -> dict:
    """Index every byte and implementation detail that can affect secilc output."""
    tools = Path(__file__).resolve().parent
    return {
        "schema": POLICY_CACHE_SCHEMA,
        "audit": audit,
        "mode": "strict_assertions" if audit else "stock_init_options",
        "compiler": {"path": argv[0], "sha256": _sha256(compiler)},
        "compiler_argv": argv,
        "policy_inputs": {name: _sha256(data) for name, data in sorted(cil.items())},
        "runtime_inputs": {name: _sha256(data) for name, data in sorted(runtime.items())},
        "implementation_sources": {
            "tools/" + name: _sha256((tools / name).read_bytes()) for name in IMPLEMENTATION_SOURCES
        },
        "policy_header_sha256": _sha256(header),
        "init_sha256": _sha256(init),
    }


def _cache_key(index: dict) -> str:
    encoded = json.dumps(index, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return _sha256(encoded)


def _read_policy_cache(directory: Path, key: str, index: dict, inputs: dict[str, str],
                       header: bytes) -> dict | None:
    path = directory / (key + ".json")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if (not isinstance(record, dict) or record.get("schema") != POLICY_CACHE_SCHEMA
            or record.get("key") != key or record.get("index") != index):
        return None
    result = record.get("result")
    encoded = record.get("output_base64")
    if not isinstance(result, dict) or not isinstance(encoded, str):
        return None
    try:
        binary = base64.b64decode(encoded, validate=True)
    except (TypeError, ValueError):
        return None
    if (result.get("mode") != index["mode"] or result.get("compiler_argv") != index["compiler_argv"]
            or result.get("neverallow_checks") != index["audit"] or result.get("inputs") != inputs
            or not isinstance(result.get("conflicts"), list)
            or not isinstance(result.get("compiler_messages"), list)):
        return None
    status = result.get("compiler_exit")
    valid = result.get("policy_compiled")
    if not isinstance(status, int) or not isinstance(valid, bool):
        return None
    compiled = status == 0 and binary.startswith(header) and len(binary) > len(header)
    if valid != compiled:
        return None
    if compiled:
        if (result.get("policy_version") != 30 or result.get("policy_bytes") != len(binary)
                or result.get("policy_sha256") != _sha256(binary)):
            return None
    elif (binary or status == 0 or result.get("policy_sha256") is not None
          or not result["conflicts"]):
        return None
    return result


def _write_policy_cache(directory: Path, key: str, index: dict, binary: bytes, result: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": POLICY_CACHE_SCHEMA,
        "key": key,
        "index": index,
        "output_base64": base64.b64encode(binary).decode("ascii"),
        "result": result,
    }
    temp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=directory,
                                         prefix="." + key[:12] + "-", suffix=".tmp",
                                         delete=False) as handle:
            temp = Path(handle.name)
            json.dump(payload, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, directory / (key + ".json"))
    except BaseException:
        if temp is not None:
            temp.unlink(missing_ok=True)
        raise


def _with_cache_status(result: dict, key: str, index: dict, *, hit: bool) -> dict:
    return {
        **result,
        "cache": {
            "schema": POLICY_CACHE_SCHEMA,
            "key": key,
            "hit": hit,
            "implementation_sources": index["implementation_sources"],
        },
    }


def compile_policy(fs, sources, *, audit: bool, cache_dir: Path | None = None) -> dict:
    """Use the assembled Pro compiler and runtime only after checking their stock origin."""
    from vrx_guest import COMPILER, Guest, LINKER, RUNTIME, WORK

    def original(path: str) -> bytes:
        data = fs.read("", "system", path)
        if data != sources.read(PRO, "system", path):
            raise ValueError("Unexpected host emulation input: " + path)
        return data

    compiler = original(COMPILER)
    apex = original("/system/apex/com.android.runtime.apex")
    with zipfile.ZipFile(io.BytesIO(apex)) as archive:
        payload = archive.read("apex_payload.img")
    files = {COMPILER: compiler}
    with io.BufferedReader(io.BytesIO(payload)) as stream:
        runtime = Volume(stream)
        for path in (LINKER, *(RUNTIME + "/lib64/bionic/" + name for name in ("libc.so", "libdl.so", "libm.so"))):
            with runtime.inode_at(path.removeprefix(RUNTIME)).open() as member:
                files[path] = member.read()
    cil = policy_inputs(fs)
    header = sources.read(BOARD, "odm", PRECOMPILED)[:20]
    if header != struct.pack("<II8sI", 0xf97cff8c, 8, b"SE Linux", 30):
        raise ValueError("Unexpected S1154 policy format")
    output = WORK + "/policy"
    # Verify the stock init argument literals identified at 0x132060..0x1320dc.
    # Init's normal split-policy compilation and the independent engineering
    # assertions are distinct. Neither result is installed in any partition.
    init = original("/system/bin/init")
    fs.release_images()
    offsets = (0x1112b, 0x210b3, 0x1dfa8, 0x18175, 0x131a3, 0x1b966, 0x1fead,
               0x1422f, 0x1a2cf, 0x19ecb)
    literals = [init[offset:init.index(b"\0", offset)].decode("ascii") for offset in offsets]
    if literals != [COMPILER, "-m", "-M", "true", "-G", "-N", "-c", "-o", "-f", "/sys/fs/selinux/null"]:
        raise ValueError("Unexpected stock init invocation")
    platform, *fragments = cil
    options = literals[1:5] if audit else literals[1:6]
    args = [platform, *options, "-c", "30", "-o", output, "-f", "/dev/null", *fragments]
    argv = [COMPILER, *args]
    runtime = {path: data for path, data in files.items() if path != COMPILER}
    index = _cache_index(compiler, runtime, cil, argv, audit=audit, header=header, init=init)
    key = _cache_key(index)
    inputs = {name: _sha256(data) for name, data in {**files, **cil}.items()}
    directory = POLICY_CACHE if cache_dir is None else cache_dir
    if cached := _read_policy_cache(directory, key, index, inputs, header):
        return _with_cache_status(cached, key, index, hit=True)

    guest = Guest({**files, **cil})
    status = guest.run(args)
    messages = guest.stderr.decode("utf-8", errors="replace").strip()
    binary = guest.outputs.get(output, b"")
    conflicts = re.findall(r"(?m)^neverallow check failed at ([^\n]+)", messages)
    valid = not status and binary.startswith(header) and len(binary) > len(header)
    if not valid and not (audit and status and conflicts):
        raise ValueError(f"Pro secilc failed ({status})\n{messages[:6000]}")
    if missing := set(cil).difference(guest.opened):
        raise ValueError(f"Compiler skipped policy files: {sorted(missing)}")
    result = {
        "mode": "strict_assertions" if audit else "stock_init_options",
        "policy_compiled": valid, "policy_version": 30, "policy_bytes": len(binary),
        "policy_sha256": _sha256(binary) if valid else None,
        "compiler_exit": status, "neverallow_checks": audit, "conflicts": conflicts,
        "compiler_argv": argv, "compiler_messages": messages.splitlines(),
        "runtime_linker_config_verified": False, "init_sha256": index["init_sha256"],
        "inputs": inputs,
        "init_load_verified": False, "service_access_verified": False,
    }
    _write_policy_cache(directory, key, index, binary, result)
    return _with_cache_status(result, key, index, hit=False)
