"""Assemble SYSTEM_B from the rebuilt base, services JAR and compiled ART files."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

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
        final = replay(work, image, commands, "tracking", V161)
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
            "candidate_bytes": image.stat().st_size, "stages": {"V152": stage152, "V161": stage161, "tracking": final},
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
