"""Keep non-personal paired firmware and layout files from the original VRX readback.

Only --import-stock reads the previous workspace. The 20 direct build inputs
already present in inputs/blobs are pinned in separate preservation receipts.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify_factory_inputs as factory
from collect_research import chunks
from reference_files import LOCAL, directory, materialize, require

PAIRED = ("abl", "cmnlib", "cmnlib64", "devcfg", "featenabler", "hyp", "imagefv", "keymaster",
          "mdtp", "mdtpsecapp", "multiimgoem", "multiimgqti", "tz", "uefisecapp",
          "vbmeta", "vbmeta_system", "xbl", "xbl_config")
NAMES = [f"{part}_{slot}.img" for part in PAIRED for slot in "ab"]
NAMES += [f"gpt_{side}{i}.bin" for i in range(6) for side in ("main", "backup")]
NAMES += [f"rawprogram{i}.xml" for i in range(6)]
LOCK = ROOT / "manifests/vrx-firmware-reference.lock.json"
BASE = LOCAL / "vrx_1154"


def location(name: str) -> Path:
    require(name in NAMES, "Unknown stock filename")
    return BASE / ("partitions" if name.endswith(".img") else "layout") / name


def archive(restore: bool) -> dict:
    stock_id = factory.factory_lock()["vrx_readback"]
    source = ROOT.parent / "vrx_device_firmware_backup" / stock_id
    if restore:
        factory.stock.stock._folder_chain(source)
        factory.verify_file(source / "super.img", factory.factory_lock()["originals"][factory.SUPER])
    doc = json.loads(LOCK.read_text("utf-8"))
    require(doc["source"] == stock_id and set(doc["files"]) == set(NAMES), "Wrong archive or selection")
    for name in NAMES:
        path = location(name)
        pin = doc["files"][name]
        directory(path.parent, create=restore)
        if restore:
            origin = source / name
            before = factory.verify_file(origin, pin)
            sha = materialize(path, chunks(origin), pin["bytes"], verify=False)
            require(factory.stamp(origin) == before and sha == pin["sha256"], "Stock changed during copy")
        else:
            factory.verify_file(path, pin)
    return {"verified": len(NAMES), "firmware": 2 * len(PAIRED), "layout_files": len(NAMES) - 2 * len(PAIRED)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--import-stock", action="store_true", help="Only restore absent files from the reviewed archive")
    print(json.dumps(archive(parser.parse_args().import_stock)))
