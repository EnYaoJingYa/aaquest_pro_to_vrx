"""Keep the Pro tracking and MR service contracts on the S1154 CPU hierarchies."""
from __future__ import annotations

import json

from vrx_ext4 import attrs
from vrx_sources import PRO, ROOT, factory

PROFILES = "/etc/task_profiles.json"
GROUPS = "/etc/init/vrx-xr-groups.rc"
POLICIES = {"trackingPolicy": "tracking", "mrSystemPolicy": "mrsystem"}
EXTRA_GROUPS = ("syncboss_events",)
MR = "/etc/init/mrsystemservice.rc"


def actions(group: str) -> list[dict]:
    return [{"Name": "JoinCgroup", "Params": {"Controller": controller, "Path": name}}
            for controller, name in (("cpuset", group), ("cpu", "xr"))]


def install_profiles(fs, sources) -> None:
    """Use the original group assignments, without the Pro kernel-specific agent."""
    source = json.loads(sources.read(PRO, "vendor", PROFILES), object_pairs_hook=factory.unique_fields)
    rows = []
    for name, group in POLICIES.items():
        expected = actions(group)
        original = [item["Actions"] for item in source["Profiles"] if item["Name"] == name]
        if original != [expected + [{"Name": "Orchestrator", "Params": {"Flags": "ALLOW_RT"}}]]:
            raise ValueError("Unexpected Pro task profile: " + name)
        rows.append({"Name": name, "Actions": expected})
    profile = {"Attributes": [], "Profiles": rows, "AggregateProfiles": []}
    metadata = attrs(sources.volume(PRO, "vendor").inode_at(PROFILES))
    fs.write(PROFILES, (json.dumps(profile, indent=2) + "\n").encode("ascii"), metadata)


def install_groups(fs) -> None:
    """Keep service options, remove the Seacliff early-boot CPU selection."""
    before, marker, rest = fs.original(MR).partition(b"on early-boot\n")
    old, service, tail = rest.partition(b"service mrsystemservice ")
    commands = [line.strip() for line in old.splitlines() if line.strip() and not line.strip().startswith(b"#")]
    if not marker or not service or commands != [
            b"mkdir /dev/cpuset/mrsystem 0750 root system", b"write /dev/cpuset/mrsystem/cpus 0-3,7",
            b"write /dev/cpuset/mrsystem/mems 0", b"chmod 0664 /dev/cpuset/mrsystem/tasks"]:
        raise ValueError("Unexpected MR scheduling block")
    fs.write(MR, before + service + tail)
    init = (ROOT / "src/hardware/vrx-xr-groups.rc").read_text(encoding="ascii")
    fs.write(GROUPS, init.encode("ascii"), attrs(fs.volume.inode_at(MR)))


def inspect_schedule(fs) -> dict:
    """Check the consumer names, framework controllers, group creation and inherited masks."""
    groups = json.loads(fs.read("", "system", "/system/etc/cgroups.json"))["Cgroups"]
    roots = {item["Controller"]: item["Path"] for item in groups}
    if roots.get("cpuset") != "/dev/cpuset" or roots.get("cpu") != "/dev/cpuctl":
        raise ValueError("Unexpected framework cgroup roots")
    profiles = json.loads(fs.read("", "vendor", PROFILES))["Profiles"]
    if profiles != [{"Name": name, "Actions": actions(group)} for name, group in POLICIES.items()]:
        raise ValueError("Incomplete XR task profiles")
    init = fs.read("", "system_ext", GROUPS).decode()
    commands = [line.strip() for line in init.splitlines() if line.strip() and not line.strip().startswith("#")]
    if commands[0] != "on early-boot" or commands.count("mkdir /dev/cpuctl/xr") != 1:
        raise ValueError("Missing XR scheduling group")
    for name, group in POLICIES.items():
        rc = fs.read("", "system_ext", f"/etc/init/{group}service.rc").decode()
        if ("    task_profiles " + name not in rc.splitlines() or "    class late_start" not in rc.splitlines()
                or "/dev/cpuset/" in rc or not any(s.startswith("mkdir /dev/cpuset/" + group + " ") for s in commands)):
            raise ValueError("Unresolved service scheduling: " + name)
        for prop in ("mems", "cpus"):
            if commands.count(f"copy /dev/cpuset/{prop} /dev/cpuset/{group}/{prop}") != 1:
                raise ValueError("Missing inherited mask: " + name)
    for group in EXTRA_GROUPS:
        if commands.count(f"mkdir /dev/cpuset/{group} 0755 system system") != 1:
            raise ValueError("Missing tracker-owned cpuset: " + group)
        for prop in ("mems", "cpus"):
            if commands.count(f"copy /dev/cpuset/{prop} /dev/cpuset/{group}/{prop}") != 1:
                raise ValueError("Missing inherited mask: " + group)
        if (commands.count(f"chown system system /dev/cpuset/{group}/tasks") != 1
                or commands.count(f"chmod 0664 /dev/cpuset/{group}/tasks") != 1):
            raise ValueError("Missing tracker cpuset ownership: " + group)
    return {"profiles": profiles, "group_creation": GROUPS, "mask_source": "cpuset parent at early-boot",
            "extra_groups": list(EXTRA_GROUPS), "unsupported_wake_affine": False,
            "orchestrator_enabled": False, "kernel_verified": False, "latency_verified": False}
