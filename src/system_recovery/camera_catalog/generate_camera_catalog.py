"""Rebuild the V365 build2 camera topology catalog from stock Quest ODM only."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import sys
from typing import Any

# Reuse the checked, locked project-local ext4 implementation.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_stock_ui_subset import load_ext4, regular, require, sha_stream

PROJECT = Path(__file__).resolve().parents[3]
DONOR = PROJECT / "inputs/quest_pro_v74/partitions/quest_odm.img"
DONOR_SHA = "cdd0593c60aa8a204a27ef3d9a7cdd1baf3e68942230cd8b95d924e638661a7e"
DONOR_SIZE = 73_330_688
CONFIG = "/etc/cameramuxmode/configv2.json"
CONFIG_SHA = "66e29785479ee167e462de94c453412849f5a660bb7f4bf2c89f2af7500761b1"
CONFIG_SIZE = 24_406
CATALOG_SHA = "0485faaa89b8cd754e00af867d8c3dc89903d30a456cfc7fcc2ee2eed0c51cdd"
CATALOG_SIZE = 751
PURPOSES = ("iot", "hand", "object", "iobt", "mr_monochrome", "active_slots")
EXPECTED_SLOTS = ([0, 2], [0, 2], [1], [0, 2], [0, 2], [0, 1, 2])
REPARSE_POINT = 0x400


def exactly_one(items: list[dict], name: str) -> dict:
    """Reject missing or ambiguous modes instead of selecting a fallback."""
    matches = [item for item in items if item["name"] == name]
    require(len(matches) == 1, "Missing or duplicate mode/purpose: " + name)
    return matches[0]


def transform(config: dict) -> bytes:
    """Render only the original world-tracking hand mode and intended slot map."""
    require(config["version"] == 3, "Unexpected donor catalog schema")
    tracking = config["cameraSystems"]["worldTracking"]
    mode = exactly_one(tracking["modes"], "handTracking")
    require(mode["configuration"] == "default", "Unexpected donor hand mode configuration")
    require(mode["frameTags"] == [1, 0, 1, 0], "Unexpected donor frame tags")
    layout = tracking["configurations"]["default"]
    require(layout["slots"] == [
        {"label": f"{index}:0", "cameraIds": [0, 1, 2, 3]} for index in range(4)
    ], "Unexpected donor camera slot configuration")
    purposes = [exactly_one(mode["purposes"], name) for name in PURPOSES]
    require(tuple(item["slots"] for item in purposes) == EXPECTED_SLOTS,
            "Unexpected donor purpose slot map")
    require("cameraIds" not in purposes[0] and "streamTypes" not in purposes[0],
            "Unexpected donor IOT stream filter")
    require(purposes[4]["cameraIds"] == [0, 1], "Unexpected monochrome camera pair")
    # Preserve historical insertion order for exact JSON output.
    fidelities = [entry for entry in mode["fidelities"] if entry["name"] in ("iot", "hands")]
    require(sorted(entry["name"] for entry in fidelities) == ["hands", "iot"],
            "Unexpected donor fidelity map")
    catalog = {"version": config["version"], "cameraSystems": {"worldTracking": {
        "niceEnabled": tracking["niceEnabled"],
        "configurations": {"default": layout},
        "modes": [{**mode, "purposes": purposes, "controlPurposes": [], "fidelities": fidelities}],
    }}}
    rendered = json.dumps(catalog, separators=(",", ":"), ensure_ascii=True)
    return rendered.encode("ascii")


def stock_config() -> bytes:
    """Read one allowlisted regular JSON file after verifying the entire stock image."""
    ext4 = load_ext4()
    with regular(DONOR).open("rb") as stream:
        require(os.fstat(stream.fileno()).st_size == DONOR_SIZE and sha_stream(stream) == DONOR_SHA,
                "Stock Quest ODM image length or SHA-256 mismatch")
        stream.seek(0)
        inode: Any = ext4.Volume(stream).inode_at(CONFIG)
        require(isinstance(inode, ext4.File), "Donor catalog is not a regular file")
        mode = int(getattr(inode.i_mode, "value", inode.i_mode))
        require(mode == 0o100644 and inode.i_size == CONFIG_SIZE, "Unexpected donor catalog metadata")
        with inode.open("rb") as member:
            config = member.read(CONFIG_SIZE + 1)
    require(len(config) == CONFIG_SIZE and hashlib.sha256(config).hexdigest() == CONFIG_SHA,
            "Stock layout file length or SHA-256 mismatch")
    return config


def fresh_run(name: str) -> Path:
    """Validate every existing output ancestor before creating a new out directory."""
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,44}", name) is not None, "Invalid run identifier")
    run = PROJECT / "out/system_recovery/camera_catalog" / name
    for path in reversed((run, *run.parents)):
        if not path.exists() and not path.is_symlink():
            continue
        require(path.is_dir() and not path.is_symlink()
                and not getattr(path.lstat(), "st_file_attributes", 0) & REPARSE_POINT,
                "Output path includes a reparse point or non-directory")
    require(run.resolve().is_relative_to(PROJECT / "out") and not run.exists(),
            "Output must be fresh and inside project out")
    return run


def build(name: str) -> dict:
    """Build a diagnostic component, never a deployed or flashable ROM."""
    run = fresh_run(name)
    catalog = transform(json.loads(stock_config()))
    digest = hashlib.sha256(catalog).hexdigest()
    require(len(catalog) == CATALOG_SIZE and digest == CATALOG_SHA,
            "Rebuilt catalog did not match the pinned historical component digest")
    header = (
        "#pragma once\ninline constexpr char vrx_meta_camera_mux_catalog[] = "
        + json.dumps(catalog.decode("ascii")) + ";\n"
    ).encode("ascii")
    files = {"world-tracking-iot-catalog.json": catalog, "vrx_meta_camera_mux_catalog.h": header}
    receipt = {
        "status": "stock_catalog_rebuilt_exact_historical_component",
        "scope": "offline camera topology configuration only",
        "input": {"image": DONOR.relative_to(PROJECT).as_posix(), "sha256": DONOR_SHA,
                  "member": CONFIG, "member_sha256": CONFIG_SHA},
        "outputs": {n: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                    for n, data in files.items()},
        "historical_catalog_digest_match": True,
        "matches_live_readback": False,
        "readback_used": False,
        "runtime_verified": False,
        "full_camera_backend_built": False,
        "release_ready": False,
        "device_operations": False,
    }
    run.mkdir(parents=True, exist_ok=False)
    for filename, data in files.items():
        with (run / filename).open("xb") as stream:
            stream.write(data)
    with (run / "receipt.json").open("x", encoding="ascii", newline="\n") as stream:
        stream.write(json.dumps(receipt, indent=2, ensure_ascii=True) + "\n")
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.run_id), indent=2, ensure_ascii=True))
    except (OSError, ValueError, KeyError, TypeError, ImportError) as error:
        parser.exit(2, f"Camera catalog build refused: {error}\n")


if __name__ == "__main__":
    main()
