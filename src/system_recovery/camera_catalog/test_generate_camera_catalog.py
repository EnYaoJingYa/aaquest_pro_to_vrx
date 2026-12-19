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
        "fidelities": [{"name": label} for label in ("hands", "other", "iot")]}
    mode["purposes"][4]["cameraIds"] = [0, 1]
    return {"version": 3, "cameraSystems": {"worldTracking": {
        "niceEnabled": True, "configurations": {"default": {"slots": [
            {"label": f"{index}:0", "cameraIds": [0, 1, 2, 3]} for index in range(4)
        ]}, "other": {}}, "modes": [mode, {"name": "other"}],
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
        self.assertEqual(len(tracking["modes"]), 1)
        mode = mode_of(rendered)
        self.assertEqual([item["name"] for item in mode["purposes"]], list(PURPOSES))
        self.assertEqual(mode["controlPurposes"], [])
        self.assertEqual([item["name"] for item in mode["fidelities"]], ["hands", "iot"])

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
