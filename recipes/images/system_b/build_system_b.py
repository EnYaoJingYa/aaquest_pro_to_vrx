"""Assemble SYSTEM_B from the rebuilt base, services JAR and compiled ART files."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = ROOT / "out"
TOOLS = ROOT / "toolchain/local/ext4"
EXT4 = ROOT / "toolchain/local/python-ext4"
sys.path[:0] = [str(HERE.parent / "system_base"), str(HERE.parent / "system_art"), str(EXT4)]
import build_system_base as base
import build_system_art
from art_inputs import JAR, ORIGINAL_JAR, SYSTEM, EXT, TARGETS, digest, require
from ext4 import Volume

V152 = "84d088bc0c3a1ff4e6d524328062d184019d161065974cd0c457a7f8ee821fe3"
V161 = "375c8a9351ea6107a2d8fbbb6a0ebafd88853fd99ea6cdd191d994acc5b94884"
# Historical debugfs script identities, normalized to LF before set_current_time.
V152_SCRIPT = "4ae6bf0dc9a0c64eaa0880cf5ff176fbf1d288e4686b17fb2b2e27a4d9327d91"
V161_SCRIPT = "768e042981104a8bb093f8230ea890a73d0825043c2b26e69813bd5d5c265b61"
V152_CLOCK = "20261119032048"
V161_CLOCK = "20261119064156"
VRX_SHA = "5a7d402029fe99a871ddb17dc43423f51f40f82b8160cd97c58ffbf253cb64ab"
WATCHDOG = "/system/etc/init/watchdogd.rc"
TRACKING = "/system/etc/trackingservice.cfg"
QUEST_TRACKING_SHA = "a371b95a3fc159147ff76bd5dcc0c44e37a535236b22b0be005782093177dfbc"
TRACKING_ATTRS = (0, 0, 0o100644, {"security.selinux": b"u:object_r:system_file:s0\0"})
WATCHDOG_SHA = "97e7d440eba1e9b18046b7dfdd22190c65edebd167af6a8a2de2401fe7a41a91"
BUILD_PROP = "/system/build.prop"
POLICY = "/system/etc/selinux/plat_sepolicy.cil"
ADB_KEYS = "/adb_keys"
ADBD_APEX = "/system/apex/com.android.adbd.apex"
OPEN_DEV_CIL = ROOT / "src/system/adbd_open_dev.cil"
ORIGINAL_ADBD_NEVERALLOW = b"(neverallow adbd domain (process (dyntransition)))\n"
ADB_MODES = ("open-dev", "secure")
ART_ORDER = ("services.art", "services.odex", "services.vdex", "ethernet-service.odex", "ethernet-service.vdex")
EXT_ORDER = tuple("oculus-system-services." + suffix for suffix in ("art", "odex", "vdex"))
PATHS = {name: "/system/framework/oat/arm64/" + name for name in ART_ORDER}
PATHS["services.jar"] = "/system/framework/services.jar"


def checked_output(path: Path, group: str) -> Path:
    """Require a normal recipe output under the project, never a reference path."""
    require(OUT / group in path.absolute().parents, "Wrong recipe output path")
    result = path.resolve(strict=True)
    require(result.is_relative_to(OUT / group) and result == path.absolute(), "Wrong recipe output path")
    require(result.is_file() and result.stat().st_nlink == 1, "Expected standalone file")
    return result


def fresh_output(path: Path) -> Path:
    """Keep staging and publication in a new directory inside this recipe's output tree."""
    dest = path.absolute()
    require(OUT / "system_b" in dest.parents and dest.resolve() == dest
            and not dest.exists() and not dest.is_symlink(), "Expected fresh output under out/system_b")
    return dest


def component(file: Path, group: str, status: str, sha: str) -> dict:
    path = checked_output(file, group)
    info = json.loads(checked_output(path.parent / "result.json", group).read_text("utf-8"))
    require(info["status"] == status and info["candidate_sha256"] == sha and info["input_sha256"] == SYSTEM,
            "Input receipt does not describe the required component")
    require(info["originals_unchanged"] is True, "Factory input integrity failure")
    require(all(info.get(flag, False) is False for flag in (
        "device_access", "historical_binary_used_as_build_input", "readback_used_as_build_input"
    )), "Unexpected input provenance")
    if group == "system_services_jar":
        require(info["device_access"] is False and info["source_jar_sha256"] == ORIGINAL_JAR
                and info["modified_dex"] == "classes2.dex", "Wrong JAR patch inputs")
    else:
        require(info["readback_used_as_build_input"] is False, "Unexpected input provenance")
    require(type(info["candidate_bytes"]) is int and path.stat().st_size == info["candidate_bytes"]
            and base.sha256(path) == sha,
            "Component differs from its receipt")
    return info


def checked_art(runs: list[Path], partition: str = "system_b") -> dict[str, Path]:
    """Validate every artifact of the requested partition, including recompiled identical VDEX."""
    expected = {"system_b": ART_ORDER, "system_ext_b": EXT_ORDER}[partition]
    outputs = {}
    for run in runs:
        report = json.loads(checked_output(run / "receipt.json", "system_art").read_text("utf-8"))
        backend = report.get("backend", "windows")
        require(backend in ("quest", "windows"), "Unknown ART backend")
        recipes = build_system_art.recipe_hashes()
        # Commit 72fd229 changed only the stock directory; the inputs and compiler are identical.
        if (recipes["art_inputs.py"] == "c13183c92f52feb4ecf4989df6cc72f554b1b41bdc981ff2406f7a2213021994"
                and report["sources"].get("art_inputs.py") == "39b0909bdcf07f4a37002a9beee1b198dbea69c43bab1c04189b5c0cd0b420a8"):
            recipes = dict(recipes, **{"art_inputs.py": report["sources"]["art_inputs.py"]})
        require(report["quest_system"] == SYSTEM and report["quest_system_ext"] == EXT
                and report["patched_jar"] == JAR
                and report["unicorn_dll"] == (None if backend == "quest" else build_system_art.UNICORN_DLL)
                and report["sources"] == recipes, "Compiler receipt identity mismatch")
        require(report["readback_used_as_input"] is False and report["historical_binary_used_as_build_input"] is False
                and report["device_operations"] == (["usb_temp_dex2oat"] if backend == "quest" else []),
                "ART inputs unverified")
        declared = set()
        for key, command in report["commands"].items():
            require(key in build_system_art.COMMANDS and isinstance(command, dict) and type(command.get("exit")) is int
                    and command == {"exit": 0, "argv_sha256": build_system_art.COMMANDS[key]},
                    "Compiler command mismatch: " + key)
            declared.update(name for name in TARGETS if name.startswith(key + "."))
        require(declared and declared == report["members"].keys(), "Incomplete compiler outputs")
        for name in declared:
            file = checked_output(run / name, "system_art")
            require(name not in outputs, "Overlapping compiler runs")
            member = report["members"][name]
            require(isinstance(member, dict) and type(member.get("bytes")) is int
                    and member == {"bytes": file.stat().st_size, "sha256": TARGETS[name]}
                    and base.sha256(file) == TARGETS[name], "Unexpected compiled member: " + name)
            outputs[name] = file
    require(set(expected) <= outputs.keys(), "Missing ART outputs for " + partition)
    return {name: outputs[name] for name in expected}


def scripts(attrs: dict) -> tuple[list[str], list[str]]:
    """Remove all six originals before allocating replacements in the archived order."""
    changes = ["rm " + path for path in PATHS.values()]
    for name, path in PATHS.items():
        uid, gid, mode, labels = attrs[name]
        require((uid, gid, mode) == (0, 0, 0o100644) and labels == {"security.selinux": b"u:object_r:system_file:s0\0"},
                "Unexpected factory metadata: " + name)
        changes.extend([
            "cd " + path.rsplit("/", 1)[0],
            f"write {name} {name}",
            f"set_inode_field {path} uid {uid}",
            f"set_inode_field {path} gid {gid}",
            f"set_inode_field {path} mode 0{mode:o}",
            f"ea_set -f {name}.security.selinux {path} security.selinux",
        ])
    deletion = ["rm " + WATCHDOG]
    for lines, pin in ((changes, V152_SCRIPT), (deletion, V161_SCRIPT)):
        require(digest(("\n".join(lines) + "\n").encode("ascii")) == pin, "Historical edit sequence changed")
    return (["set_current_time " + V152_CLOCK, *changes],
            ["set_current_time " + V161_CLOCK, *deletion])


def tracking_config(stock: bytes) -> bytes:
    """Select the HMD-tracked ring engine before the first TOML table."""
    require(digest(stock) == QUEST_TRACKING_SHA, "Unexpected Quest Pro tracking configuration")
    # v74 reads this top-level key before constructing ConstellationTrackingGlue.
    # Physical marker positions still come from the VRX controller provider.
    return b'nice_constellation = "jedi"\n\n' + stock


def tracking_commands(work: Path, volume: Volume) -> list[str]:
    require(base.inode_attrs(volume, TRACKING) == TRACKING_ATTRS, "Wrong TrackingService metadata")
    node = volume.inode_at(TRACKING)
    require(node.i_links_count == 1, "Unexpected tracking configuration alias")
    (work / "trackingservice.cfg").write_bytes(tracking_config(node.open().read()))
    (work / "tracking.label").write_bytes(TRACKING_ATTRS[3]["security.selinux"])
    return ["set_current_time " + V161_CLOCK,
            "rm " + TRACKING, "cd /system/etc", "write trackingservice.cfg trackingservice.cfg",
            f"set_inode_field {TRACKING} uid 0", f"set_inode_field {TRACKING} gid 0",
            f"set_inode_field {TRACKING} mode 0100644",
            f"ea_set -f tracking.label {TRACKING} security.selinux"]


def property_values(data: bytes) -> dict[bytes, list[bytes]]:
    """Parse build.prop values without losing duplicates."""
    values: dict[bytes, list[bytes]] = {}
    for raw in data.splitlines():
        line = raw.strip()
        if not line or line.startswith(b"#"):
            continue
        key, separator, value = line.partition(b"=")
        if separator:
            values.setdefault(key.strip(), []).append(value.strip())
    return values


def open_dev_build_prop(original: bytes) -> bytes:
    """Enable userdebug identity, unauthenticated USB ADB and root adbd by default."""
    updated = original
    for key, old, new in (
        (b"ro.build.type", b"user", b"userdebug"),
        (b"ro.debuggable", b"0", b"1"),
        (b"ro.adb.secure", b"1", b"0"),
    ):
        pattern = rb"(?m)^" + re.escape(key) + rb"=(.*)$"
        require(re.findall(pattern, updated) == [old], "Unexpected original " + key.decode())
        updated = re.sub(pattern, key + b"=" + new, updated, count=1)
    require(re.findall(rb"(?m)^ro\.secure=(.*)$", updated) == [b"1"],
            "Open-dev must keep ro.secure=1")
    require(re.findall(rb"(?m)^persist\.sys\.usb\.config=(.*)$", updated) == [b"adb"],
            "Open-dev requires persist.sys.usb.config=adb")
    require(not re.search(rb"(?m)^service\.adb\.root=", updated),
            "Unexpected pre-existing service.adb.root")
    return updated.rstrip(b"\n") + b"\nservice.adb.root=1\n"


def verify_open_dev_build_prop(data: bytes) -> None:
    """Independently validate the final open-dev properties."""
    values = property_values(data)
    expected = {
        b"ro.build.type": b"userdebug",
        b"ro.debuggable": b"1",
        b"ro.secure": b"1",
        b"ro.adb.secure": b"0",
        b"service.adb.root": b"1",
        b"persist.sys.usb.config": b"adb",
    }
    for key, value in expected.items():
        require(values.get(key) == [value], "Incorrect open-dev property: " + key.decode())


def open_dev_fragment() -> bytes:
    fragment = OPEN_DEV_CIL.read_bytes()
    require(fragment.endswith(b"\n") and b"(typepermissive su)" in fragment,
            "Invalid open-dev adbd SELinux fragment")
    return fragment


def open_dev_policy(original: bytes) -> bytes:
    """Allow only the standard userdebug adbd -> su transition."""
    fragment = open_dev_fragment()
    require(original.count(ORIGINAL_ADBD_NEVERALLOW) == 1,
            "Unexpected original adbd dyntransition rule")
    for marker in (
        b"(typeattribute vrx_adbd_dyntransition_targets)",
        b"(allow adbd self (process (setcurrent)))",
        b"(allow adbd su (process (dyntransition)))",
        b"(typepermissive su)",
    ):
        require(marker not in original, "Open-dev SELinux delta already present")
    return original.replace(ORIGINAL_ADBD_NEVERALLOW, fragment)


def verify_open_dev_policy(data: bytes) -> None:
    require(ORIGINAL_ADBD_NEVERALLOW not in data, "Open-dev policy still blocks adbd root")
    lines = data.splitlines()
    for rule in open_dev_fragment().splitlines():
        if rule and not rule.startswith(b";"):
            require(lines.count(rule) == 1, "Missing or duplicate open-dev SELinux rule")


def verify_adbd_apex(volume: Volume) -> dict:
    """Confirm the locked Pro ADBD APEX supports its root seclabel service."""
    apex = volume.inode_at(ADBD_APEX).open().read()
    with ZipFile(io.BytesIO(apex)) as archive:
        payload = archive.read("apex_payload.img")
    with io.BufferedReader(io.BytesIO(payload)) as stream:
        init = Volume(stream).inode_at("/etc/init.rc").open().read()
    block = (
        b"service adbd /apex/com.android.adbd/bin/adbd --root_seclabel=u:r:su:s0\n"
        b"    class core\n"
        b"    socket adbd seqpacket 660 system system\n"
        b"    disabled\n"
        b"    override\n"
        b"    seclabel u:r:adbd:s0\n"
    )
    require(block in init, "Quest ADBD APEX cannot enter the su domain")
    return {"sha256": hashlib.sha256(apex).hexdigest(),
            "root_seclabel": "u:r:su:s0", "service_override": True}


def open_dev_commands(work: Path, volume: Volume) -> tuple[list[str], dict]:
    """Rewrite only build.prop and platform policy, and remove the pinned host key."""
    adbd = verify_adbd_apex(volume)
    prop_attrs = base.inode_attrs(volume, BUILD_PROP)
    policy_attrs = base.inode_attrs(volume, POLICY)
    for label, attrs in (("build.prop", prop_attrs), ("platform policy", policy_attrs)):
        require(set(attrs[3]) == {"security.selinux"},
                "Unexpected " + label + " attributes")
    key = volume.inode_at(ADB_KEYS)
    require(key.i_mode.value >> 12 == 8 and key.i_links_count == 1,
            "Unexpected /adb_keys entry")
    prop = open_dev_build_prop(volume.inode_at(BUILD_PROP).open().read())
    policy = open_dev_policy(volume.inode_at(POLICY).open().read())
    verify_open_dev_build_prop(prop)
    verify_open_dev_policy(policy)

    prop_name = "open_dev_build.prop"
    policy_name = "open_dev_plat_sepolicy.cil"
    (work / prop_name).write_bytes(prop)
    (work / (prop_name + ".security.selinux")).write_bytes(
        prop_attrs[3]["security.selinux"])
    (work / policy_name).write_bytes(policy)
    (work / (policy_name + ".security.selinux")).write_bytes(
        policy_attrs[3]["security.selinux"])

    uid, gid, mode, _ = prop_attrs
    p_uid, p_gid, p_mode, _ = policy_attrs
    commands = [
        "set_current_time " + V161_CLOCK,
        "rm " + BUILD_PROP,
        "cd /system",
        f"write {prop_name} build.prop",
        f"set_inode_field {BUILD_PROP} uid {uid}",
        f"set_inode_field {BUILD_PROP} gid {gid}",
        f"set_inode_field {BUILD_PROP} mode 0{mode:o}",
        f"ea_set -f {prop_name}.security.selinux {BUILD_PROP} security.selinux",
        "cd /",
        "rm " + POLICY,
        "cd /system/etc/selinux",
        f"write {policy_name} plat_sepolicy.cil",
        f"set_inode_field {POLICY} uid {p_uid}",
        f"set_inode_field {POLICY} gid {p_gid}",
        f"set_inode_field {POLICY} mode 0{p_mode:o}",
        f"ea_set -f {policy_name}.security.selinux {POLICY} security.selinux",
        "cd /",
        "rm " + ADB_KEYS,
    ]
    return commands, {"build_prop": prop, "build_prop_attrs": prop_attrs,
                      "policy": policy, "policy_attrs": policy_attrs, "adbd_apex": adbd}


def verify_open_dev_applied(volume: Volume, expected: dict) -> None:
    require(volume.inode_at(BUILD_PROP).open().read() == expected["build_prop"]
            and base.inode_attrs(volume, BUILD_PROP) == expected["build_prop_attrs"],
            "Open-dev build.prop was not installed correctly")
    require(volume.inode_at(POLICY).open().read() == expected["policy"]
            and base.inode_attrs(volume, POLICY) == expected["policy_attrs"],
            "Open-dev SELinux policy was not installed correctly")
    verify_open_dev_build_prop(expected["build_prop"])
    verify_open_dev_policy(expected["policy"])
    try:
        volume.inode_at(ADB_KEYS)
    except FileNotFoundError:
        pass
    else:
        raise ValueError("Open-dev image still contains /adb_keys")


def verify_secure_adb(volume: Volume) -> None:
    """Confirm the opt-in secure mode keeps host authentication and pinned trust."""
    values = property_values(volume.inode_at(BUILD_PROP).open().read())
    for key, value in (
        (b"ro.build.type", b"user"), (b"ro.debuggable", b"0"),
        (b"ro.secure", b"1"), (b"ro.adb.secure", b"1"),
        (b"persist.sys.usb.config", b"adb"),
    ):
        require(values.get(key) == [value], "Incorrect secure-mode property: " + key.decode())
    require(volume.inode_at(ADB_KEYS).open().read() == base.authorized_adb_key(),
            "Secure mode ADB key mismatch")


def validate_stock() -> None:
    """Repeat the V161 Lenovo stock absence check using the locked 1154 partition."""
    stock = ROOT / "inputs/vrx_1154/partitions/vrx_system_b.img"
    require(base.sha256(stock) == VRX_SHA, "Unexpected Lenovo SYSTEM")
    with stock.open("rb") as stream:
        names = base.directory_names(Volume(stream), "/system/etc/init")
        require(names and "watchdogd.rc" not in names, "Unexpected Lenovo watchdog service")


def replay(work: Path, image: Path, commands: list[str], label: str, expected: str) -> dict:
    """Run the locked ext4 tools, then record each stage identity."""
    script = work / "system.debugfs.txt"
    script.write_text("\n".join(commands) + "\n", encoding="ascii")
    code = base.run_tool([str(TOOLS / "debugfs.exe"), "-w", "-f", script.name, image.name],
                         work / "debugfs.log", cwd=work)
    require(code == 0, f"{label} debugfs returned {code}")
    result = base.run_tool([str(TOOLS / "e2fsck.exe"), "-fn", image.name], work / "check.log", cwd=work)
    require(result == 0, f"{label} e2fsck returned {result}")
    actual = base.sha256(image)
    return {"image_sha256": actual, "matches_historical_image": actual == expected, "e2fsck_exit": result, "debugfs_exit": code}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--system-base", type=Path, required=True)
    parser.add_argument("--jar", type=Path, required=True)
    parser.add_argument("--art-runs", nargs="+", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--adb-mode", choices=ADB_MODES, default="open-dev")
    args = parser.parse_args()
    dest = fresh_output(args.output)
    for name, pin in base.TOOLS.items():
        require(base.sha256(TOOLS / name) == pin, "Ext4 tool mismatch: " + name)
    require(base.ext4_fingerprint(EXT4) == base.EXT4_PY_SHA, "Unverified ext4 reader")
    require(base.sha256(EXT4 / "crcmod/_crcfunext.cp310-win_amd64.pyd") == base.CRC_EXTENSION_SHA,
            "Unverified CRC extension")
    files = checked_art(args.art_runs)
    component(args.jar, "system_services_jar", "exact_v152_services_jar_rebuilt", JAR)
    files["services.jar"] = args.jar
    system_base = component(args.system_base, "system_base", "exact_system_base_rebuilt", base.TARGET_BASE_SHA)
    require(type(system_base["e2fsck_exit"]) is int and system_base["e2fsck_exit"] == 0, "Invalid SYSTEM base filesystem")
    validate_stock()
    with args.system_base.open("rb") as stream:
        volume = Volume(stream)
        attrs = {key: base.inode_attrs(volume, name) for key, name in PATHS.items()}
        require(digest(volume.inode_at(WATCHDOG).open().read()) == WATCHDOG_SHA, "Watchdog mismatch")
        require(digest(volume.inode_at(PATHS["services.jar"]).open().read()) == ORIGINAL_JAR,
                "Original services.jar mismatch")
    script152, script161 = scripts(attrs)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
        work = Path(folder)
        image = work / "system.img"
        shutil.copyfile(args.system_base, image)
        for key, file in files.items():
            shutil.copyfile(file, work / key)
            (work / (key + ".security.selinux")).write_bytes(attrs[key][3]["security.selinux"])
        stage152 = replay(work, image, script152, "V152", V152)
        stage161 = replay(work, image, script161, "V161", V161)
        with image.open("rb") as stream:
            commands = tracking_commands(work, Volume(stream))
        tracking = replay(work, image, commands, "tracking", V161)
        stages = {"V152": stage152, "V161": stage161, "tracking": tracking}
        pre_adb_sha256 = tracking["image_sha256"]
        final = tracking
        adb_evidence: dict = {"mode": args.adb_mode}
        if args.adb_mode == "open-dev":
            with image.open("rb") as stream:
                open_commands, open_expected = open_dev_commands(work, Volume(stream))
            open_stage = replay(work, image, open_commands, "open-dev", V161)
            with image.open("rb") as stream:
                verify_open_dev_applied(Volume(stream), open_expected)
            stages["open-dev"] = open_stage
            final = open_stage
            adb_evidence.update({
                "default_usb": True, "host_authentication": False,
                "default_root": True, "adb_keys_present": False,
                "adbd_apex": open_expected["adbd_apex"],
                "selinux_delta_sha256": hashlib.sha256(open_dev_fragment()).hexdigest(),
            })
        else:
            with image.open("rb") as stream:
                verify_secure_adb(Volume(stream))
            adb_evidence.update({
                "default_usb": True, "host_authentication": True,
                "default_root": False, "adb_keys_present": True,
                "host_public_key_sha256": hashlib.sha256(base.authorized_adb_key()).hexdigest(),
            })
        require(image.stat().st_size == base.TARGET_BASE_BYTES, "SYSTEM partition size")
        with image.open("rb") as stream:
            volume = Volume(stream)
            expected = (work / "trackingservice.cfg").read_bytes()
            require(volume.inode_at(TRACKING).open().read() == expected and
                    base.inode_attrs(volume, TRACKING) == TRACKING_ATTRS,
                    "TrackingService configuration was not installed correctly")
            for key, file in files.items():
                require(volume.inode_at(PATHS[key]).open().read() == file.read_bytes(),
                        "Installed system member differs: " + key)
            names = base.directory_names(volume, "/system/etc/init")
            require(names and "watchdogd.rc" not in names, "Unexpected watchdog init service")
        report = {
            "matches_historical_image": final["matches_historical_image"], "runtime_validated": False,
            "partition": "system_b", "candidate_sha256": final["image_sha256"],
            "candidate_bytes": image.stat().st_size, "stages": stages,
            "adb_mode": args.adb_mode, "adb": adb_evidence,
            "pre_adb_sha256": pre_adb_sha256,
            "tracking_config_sha256": digest(expected),
            "system_base": args.system_base.parent.name, "services_jar": args.jar.parent.name,
            "art_runs": [path.name for path in args.art_runs], "e2fsck_exit": final["e2fsck_exit"],
            "input_sha256": system_base["candidate_sha256"],
            "replacement_sha256": {name: TARGETS[name] for name in ART_ORDER} | {"services.jar": JAR},
            "historical_binary_used_as_build_input": False,
            "device_access": False, "readback_used_as_build_input": False, "deployable": False,
        }
        # Publish both files together. A failed write must not leave a candidate without a receipt.
        ready = work / "ready"
        ready.mkdir()
        (ready / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        image.rename(ready / "system_b.img")
        ready.rename(dest)
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
