"""Build one camera request schedule for the v74 readers. No physical frame tagging."""
from __future__ import annotations

import json

from vrx_ext4 import attrs
from vrx_sources import PRO, Q2, Q3, factory

DIRECTORY = "/etc/cameramuxmode"
LEGACY = DIRECTORY + "/config.json"
PROFILE = DIRECTORY + "/configv2.json"


def parse(data: bytes) -> dict:
    return json.loads(data, object_pairs_hook=factory.unique_fields)


def encode(data: dict) -> bytes:
    return (json.dumps(data, separators=(",", ":")) + "\n").encode("ascii")


def tables(sources, config: dict) -> tuple[dict, dict]:
    """Keep the original Q2 mode names and Pro MR subscription. No eye or depth modes."""
    if config["tracking"] != {"client": Q2, "mixed_reality": PRO} or config["controller"]["mode_candidate"] != "JEDI":
        raise ValueError("Camera consumers changed")
    if sorted(sum(config["cameras"].values(), [])) != list(range(6)) or any(
            len(config["cameras"][s]) != 2 for s in ("tracking", "ctrl-tracking", "rgb")):
        raise ValueError("Review VRX physical camera grouping")
    models = {}
    for model in (Q2, PRO, Q3):
        profile = parse(sources.read(model, "odm", PROFILE))
        if profile["version"] != 3:
            raise ValueError("Camera mode schema changed")
        models[model] = profile["cameraSystems"]
    # The Pro consumer requests a single COLOR frame type. The Q3 schema
    # demonstrates a simultaneous pair in one slot, without two MR subscriptions.
    color = models[PRO]["color"]
    slots = color["configurations"]["default"]["slots"]
    pair = models[Q3]["color"]["configurations"]["default"]["slots"]
    if (slots != [{"label": "default", "cameraIds": [4]}] or
            pair != [{"label": "default", "cameraIds": [4, 5]}]):
        raise ValueError("Unknown v74 color topology")
    slots[0]["cameraIds"] = pair[0]["cameraIds"]
    combined = {"version": 3, "cameraSystems": {"worldTracking": models[Q2]["worldTracking"], "color": color}}
    legacy = parse(sources.read(Q2, "product", LEGACY))
    mr = parse(sources.read(PRO, "product", LEGACY))
    for mode, row in legacy.items():
        subscription = row["consumerToFrameTypesMap"]["MrSystemService"]
        if ("COLOR" not in mr[mode]["consumerToFrameTypesMap"]["MrSystemService"]
                or subscription != ["GENERIC_SLOT_0"]):
            raise ValueError("Review original MR subscriptions")
        subscription.append("COLOR")
    validate(legacy, combined)
    return legacy, combined


def validate(legacy: dict, profile: dict) -> dict:
    """Validate consumer and exposure ownership together on decoded image data."""
    systems = profile["cameraSystems"]
    if set(systems) != {"worldTracking", "color"} or profile["version"] != 3:
        raise ValueError("Unexpected camera subsystem")
    world = systems["worldTracking"]
    slots = world["configurations"]["default"]["slots"]
    if [s["cameraIds"] for s in slots] != [[0, 1, 2, 3]] * 4:
        raise ValueError("Incomplete four-camera observation")
    ring = {"default", "handsAndControllers"}
    names = [m["name"] for m in world["modes"]]
    if len(names) != 4 or set(names) != ring | {"handTracking", "handTrackingExtraSlots"}:
        raise ValueError("Missing or duplicate tracking mode")
    schedule = {}
    for mode in world["modes"]:
        name = mode["name"]
        uses = {p["name"]: p["slots"] for p in mode["purposes"] + mode["controlPurposes"]}
        led = mode["capabilities"].get("constellation_led", {}).get("slots", [])
        expected = [1, 3] if name in ring else []
        if not (mode["configuration"] == "default" and uses["active_slots"] == [0, 1, 2, 3]
                and uses["iot"] == uses["iotExposureControl"] == uses["mr_monochrome"] == [0, 2]
                and uses["constellation"] == uses["constellationExposureControl"] == led == expected
                and uses["handExposureControl"] == ([] if expected else [1, 3])
                and mode["frameTags"] == ([1, 0, 1, 0] if expected else [1, 2, 1, 2])):
            raise ValueError("Inconsistent frame ownership: " + name)
        schedule[name] = {"world": uses["iot"], "hand": uses["hand"], "ring": led}
    color = systems["color"]
    rgb = color["configurations"]["default"]["slots"]
    mode, = color["modes"]
    if (rgb != [{"label": "default", "cameraIds": [4, 5]}] or mode["configuration"] != "default"
            or mode["controlPurposes"] != [{"name": "exposureControl", "slots": [0]}]
            or {u["name"]: u["slots"] for u in mode["purposes"]} != {"passthrough": [0], "active_slots": [0]}):
        raise ValueError("Inconsistent paired color request")
    if set(legacy) != {"default", "HandTracking", "HandTrackingUseIOT"}:
        raise ValueError("Unexpected legacy selection")
    for name, row in legacy.items():
        requests = row["consumerToFrameTypesMap"]
        owner = "ConstellationTracking" if name == "default" else "HandTracking"
        if (requests["MrSystemService"] != ["GENERIC_SLOT_0", "COLOR"]
                or requests["InsideOutTrackingEngine"] != ["GENERIC_SLOT_0"]
                or requests.get("ConstellationTrackingEngine", []) != (["GENERIC_SLOT_1"] if name == "default" else [])
                or row["frameTypeToExposureAlgorithmMap"] != {"GENERIC_SLOT_0": "InsideOutTracking",
                                                              "GENERIC_SLOT_1": owner}):
            raise ValueError("Legacy camera request mismatch: " + name)
    return {"logical_slots": schedule, "color_logical_ids": rgb[0]["cameraIds"],
            "physical_mapping_verified": False, "runtime_reader_verified": False,
            "led_timing_verified": False, "stereo_mr_verified": False}


def install(fs, sources, config, partition: str) -> dict:
    legacy, profile = tables(sources, config)
    if partition == "product":
        fs.write(LEGACY, encode(legacy))
        fs.write(PROFILE, encode(profile))
    elif partition == "odm":
        stock = sources.volume(PRO, "odm")
        fs.mkdir(DIRECTORY, attrs(stock.inode_at(DIRECTORY), directory=True))
        fs.write(PROFILE, encode(profile), attrs(stock.inode_at(PROFILE)))
    else:
        raise ValueError("Unexpected camera mode partition")
    return validate(legacy, profile)


def inspect(fs, sources, config) -> dict:
    legacy = parse(fs.read("", "product", LEGACY))
    product = fs.read("", "product", PROFILE)
    if product != fs.read("", "odm", PROFILE):
        raise ValueError("Two different v74 camera schedules")
    profile = parse(product)
    if (legacy, profile) != tables(sources, config):
        raise ValueError("Camera request tables differ from the selected tracking and MR stack")
    service = fs.read("", "system_ext", "/bin/cameramuxmodeservice")
    if ("/product" + LEGACY).encode() + b"\0" not in service:
        raise ValueError("Review camera mode reader")
    return validate(legacy, profile)
