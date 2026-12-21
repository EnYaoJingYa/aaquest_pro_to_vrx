"""Verify the live build recipe and the world schedule embedded in a new camera service."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_camera_catalog import PROJECT, check_embedded, current_catalog
from build_stock_ui_subset import regular, require


def verify(run_id: str) -> dict:
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,44}", run_id) is not None, "Invalid camera run")
    root = PROJECT / "out/camera" / ("aaquest_camera_" + run_id) / ("service-" + run_id)
    service = regular(root / "vrx-meta-camera-service")
    receipt = json.loads(regular(root / "receipt.json").read_bytes())
    catalog = current_catalog()
    require(0 < service.stat().st_size <= 2 * 1024 * 1024, "Unexpected service length")
    require(receipt["catalog_sha256"] == sha256(catalog).hexdigest() and
            receipt["service"]["sha256"] == sha256(service.read_bytes()).hexdigest(),
            "The service receipt does not match this build")
    check_embedded(service, catalog)
    modes = json.loads(catalog)["cameraSystems"]["worldTracking"]["modes"]
    require(len(modes) == 2 and {m["name"] for m in modes} == {"handTracking", "handsAndControllers"},
            "Missing camera operation mode")
    for mode in modes:
        slots = {item["name"]: item["slots"] for item in mode["purposes"]}
        require(slots.get("constellation") == [1, 3] and slots.get("ambient_controller") == [0, 2]
                and mode["capabilities"]["constellation_led"]["slots"] == [1, 3],
                "Controller observation schedule mismatch")
    return {"run_id": run_id, "catalog_bytes": len(catalog), "embedded": True,
            "modes": [{key: m[key] for key in ("name", "purposes", "fidelities")} for m in modes],
            "runtime_verified": False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True, help="Completed camera-from-persist build name")
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.run_id), indent=2))
    except (OSError, ValueError, KeyError, TypeError, ImportError) as error:
        parser.exit(2, f"Camera service verification failed: {error}\n")


if __name__ == "__main__":
    main()
