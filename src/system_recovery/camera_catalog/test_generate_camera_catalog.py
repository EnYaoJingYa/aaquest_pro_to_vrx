"""Synthetic checks for the catalog transform and output confinement."""
import copy
import json
import unittest

from generate_camera_catalog import EXPECTED_SLOTS, PURPOSES, fresh_run, transform


def fixture() -> dict:
    """Construct a synthetic config, not an image or a historical component."""
    mode = {"name": "handTracking", "configuration": "default", "purposes": [
        {"name": name, "slots": slots.copy()} for name, slots in zip(PURPOSES, EXPECTED_SLOTS, strict=True)
    ], "controlPurposes": ["unrelated"], "frameTags": [1, 0, 1, 0],
        "fidelities": [{"name": "hands", "levelRange": [1, 4]}, {"name": "other"},
                       {"name": "iot", "levelRange": [2, 5]}]}
    mode["purposes"][4]["cameraIds"] = [0, 1]
    idle = copy.deepcopy(mode)
    idle["name"] = "selfTrackedControllerTracking"
    idle["purposes"][1]["slots"] = []
    idle["fidelities"][0]["levelRange"] = [0, 0]
    ruby = {"name": "rubyTracking", "configuration": "default", "frameTags": [1, 0, 1, 0],
            "purposes": [{"name": "constellation", "slots": [1]}],
            "capabilities": {"constellation_led": {"slots": [1]}}}
    return {"version": 3, "cameraSystems": {"worldTracking": {
        "niceEnabled": True, "configurations": {"default": {"slots": [
            {"label": f"{index}:0", "cameraIds": [0, 1, 2, 3]} for index in range(4)
        ]}, "other": {}}, "modes": [mode, idle, ruby],
    }, "unrelated": {}}}


def mode_of(config: dict) -> dict:
    return config["cameraSystems"]["worldTracking"]["modes"][0]


class CatalogTests(unittest.TestCase):
    def test_exact_scope_and_encoding(self) -> None:
        raw = fixture()
        first = transform(raw)
        self.assertEqual(first, transform(copy.deepcopy(raw)))
        self.assertNotIn(b"\n", first)
        rendered = json.loads(first)
        self.assertEqual(list(rendered["cameraSystems"]), ["worldTracking"])
        tracking = rendered["cameraSystems"]["worldTracking"]
        self.assertEqual(list(tracking["configurations"]), ["default"])
        self.assertEqual([m["name"] for m in tracking["modes"]], ["handTracking", "handsAndControllers"])
        self.assertEqual(tracking["modes"][0]["purposes"], tracking["modes"][1]["purposes"])
        mode = mode_of(rendered)
        self.assertEqual([item["name"] for item in mode["purposes"]],
                         [*PURPOSES, "constellation", "ambient_controller"])
        slots = {p["name"]: p["slots"] for p in mode["purposes"]}
        self.assertEqual(slots["constellation"], [1, 3])
        self.assertEqual(slots["ambient_controller"], [0, 2])
        self.assertEqual(slots["active_slots"], [0, 1, 2, 3])
        self.assertEqual(slots["object"], [0, 2])
        self.assertEqual(mode["capabilities"]["constellation_led"]["slots"], slots["constellation"])
        self.assertEqual(mode["controlPurposes"], [])
        self.assertEqual({f["name"]: f["levelRange"] for f in mode["fidelities"]},
                         {"hands": [0, 4], "iot": [2, 5], "keyboard": [0, 0],
                          "scene_reconstruction": [0, 0], "constellation": [0, 4], "iobt": [0, 0]})
        self.assertEqual(mode["purposes"][1], {"name": "hand", "slots": [0, 2]})
        self.assertEqual(raw, fixture())

    def test_require_matching_idle_and_active_schedules(self) -> None:
        for change in ("idle", "tags", "slots", "sensor", "extra"):
            raw = fixture()
            active, idle, _ = raw["cameraSystems"]["worldTracking"]["modes"]
            if change == "idle":
                idle["fidelities"][0]["levelRange"] = [1, 1]
            elif change == "tags":
                idle["frameTags"][1] = 2
            elif change == "slots":
                idle["purposes"][0]["slots"] = [0]
            elif change == "sensor":
                active["purposes"][1]["cameraIds"] = [2, 3]
            else:
                active["fidelities"][0]["levelRange"] = [1, 5]
            with self.subTest(change=change), self.assertRaises(ValueError):
                transform(raw)

    def test_missing_or_duplicate_purpose_refused(self) -> None:
        for duplicate in (False, True):
            raw = fixture()
            values = mode_of(raw)["purposes"]
            item = values.pop(0)
            if duplicate:
                values.extend([item, copy.deepcopy(item)])
            with self.subTest(duplicate=duplicate), self.assertRaises(ValueError):
                transform(raw)

    def test_physical_slot_drift_refused(self) -> None:
        raw = fixture()
        mode_of(raw)["purposes"][0]["slots"] = [1, 2]
        with self.assertRaises(ValueError):
            transform(raw)

    def test_reject_controller_label_on_ambient_frame(self) -> None:
        raw = fixture()
        raw["cameraSystems"]["worldTracking"]["modes"][2]["purposes"][0]["slots"] = [0]
        with self.assertRaises(ValueError):
            transform(raw)

    def test_unexpected_iot_filter_refused(self) -> None:
        raw = fixture()
        mode_of(raw)["purposes"][0]["cameraIds"] = [0]
        with self.assertRaises(ValueError):
            transform(raw)

    def test_parent_path_refused(self) -> None:
        with self.assertRaises(ValueError):
            fresh_run("../outside")


if __name__ == "__main__":
    unittest.main()
