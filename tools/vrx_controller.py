"""Package the single S1154 command owner and its private Quest pairing interface."""
from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile

from vrx_ext4 import attrs
from vrx_native import LIB, SOURCE, compile_observation

NAME = "vrx-controller"
PROGRAM = "/bin/hw/" + NAME
LIBRARIES = ("/lib64/libvrx_controller.so", "/lib64/" + LIB)
RC = "/etc/init/" + NAME + ".rc"
MANIFEST = "/etc/vintf/manifest/" + NAME + ".xml"
INTERFACE = "vendor.vrx.hardware.controller@1.0::IPairing"
CONTEXTS = {
    "file": [(b"/vendor/bin/hw/vrx-controller", b"vrx_controller_exec")],
    "hwservice": [(b"vendor.vrx.hardware.controller::IPairing", b"vrx_pair_hwservice")],
}
EXEC = (0, 2000, 0o100755, b"u:object_r:vrx_controller_exec:s0\0")


def install(fs, sources, config: dict) -> dict:
    """Use the same source recipe as native, never its previous published files."""
    digests = {}
    with tempfile.TemporaryDirectory(dir=fs.work, prefix="controller-") as folder:
        work = Path(folder)
        compile_observation(work, sources, config)
        shared = attrs(fs.volume.inode_at("/lib64/libssc.so"))
        for path in (PROGRAM, *LIBRARIES):
            data = (work / "publish" / Path(path).name).read_bytes()
            fs.write(path, data, EXEC if path == PROGRAM else shared)
            digests[path] = hashlib.sha256(data).hexdigest()
    for path, template in ((RC, "/etc/init/qvrd_vndr.rc"), (MANIFEST, "/etc/vintf/manifest/power.xml")):
        fs.write(path, (SOURCE / Path(path).name).read_bytes(), attrs(fs.volume.inode_at(template)))
    return {"vendor_sha256": digests, "pairing_instance": INTERFACE + "/default",
            "device_verified": False, "stock_cms_connected": False, "tracking_provider_registered": False}


def inspect(fs, board: dict, entries: set[str]) -> dict:
    """Check the command owner in the image without declaring tracking readiness."""
    from vrx_vintf import manifests

    def read(path):
        return fs.read("", "vendor", path)

    root = fs.volume("", "vendor")
    row = board[NAME]
    endpoint = INTERFACE + " default"
    service = INTERFACE + "/default"
    providers = [h for part in ("vendor", "odm") for m in manifests(fs, part)
                 for h in m.findall("hal") if h.findtext("name") == INTERFACE.split("@")[0]]
    if (service not in entries or len(providers) != 1 or providers[0].findtext("transport") != "hwbinder"
            or [name for name, decl in board.items() if endpoint in decl["interfaces"]] != [NAME]
            or row["interfaces"] != [endpoint] or row["program"] != "/vendor" + PROGRAM
            or row["user"] != ["system"] or row["group"] != ["system"] or row["class"] != ["late_start"]
            or row["args"] or row["disabled"] or not row.get("oneshot") or row["onrestart"]):
        raise ValueError("Inconsistent VRX pairing service declaration")
    for path in (RC, MANIFEST):
        if read(path) != (SOURCE / Path(path).name).read_bytes():
            raise ValueError("Stale VRX pairing configuration: " + path)
    shared = attrs(root.inode_at("/lib64/libssc.so"))
    if attrs(root.inode_at(PROGRAM)) != EXEC or any(attrs(root.inode_at(p)) != shared for p in LIBRARIES):
        raise ValueError("Invalid VRX controller file metadata")
    base = "/etc/selinux/vendor_"
    for kind, rules in CONTEXTS.items():
        lines = read(base + kind + "_contexts").splitlines()
        for key, label in rules:
            matches = [line.split() for line in lines if line.split()[:1] == [key]]
            if matches != [[key, b"u:object_r:" + label + b":s0"]]:
                raise ValueError("Conflicting VRX controller context")
    if read(base + "sepolicy.cil").count((SOURCE / "vrx_controller.cil").read_bytes()) != 1:
        raise ValueError("Controller policy missing or changed")
    return {"instance": service, "inventory_before_registration": True,
            "vendor_sha256": {path: hashlib.sha256(read(path)).hexdigest() for path in (PROGRAM, *LIBRARIES)},
            "registered_on_device": False, "cms_calls_verified": False, "tracking_verified": False}
