"""Unit checks for the unified source-build lane registry."""

from __future__ import annotations

from pathlib import Path
import importlib.util
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_sources", ROOT / "tools/build_sources.py")
build_sources = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = build_sources
SPEC.loader.exec_module(build_sources)


class SourceBuildTests(unittest.TestCase):
    def test_lane_scripts_exist(self) -> None:
        for lane in build_sources.lanes().values():
            self.assertTrue((ROOT / lane.script).is_file(), lane.script)

    def test_required_new_lanes_present(self) -> None:
        registry = build_sources.lanes()
        for name in (
            "camera-profile",
            "camera-init-rc",
            "system-ext-vintf",
            "mrengine",
            "system-ext-native",
            "system-ext-tracking",
            "system-ext-config",
            "system-ext-xrcb",
            "camera-backend",
            "camera-service",
            "camera-from-persist",
            "odm-xr-apex",
            "odm-b",
        ):
            self.assertIn(name, registry)
        self.assertEqual(registry["camera-service"].depends_on, ("camera-backend",))

    def test_run_tag_validation(self) -> None:
        build_sources.validate_tag("verify-1")
        with self.assertRaises(ValueError):
            build_sources.validate_tag("UPPER")
        with self.assertRaises(ValueError):
            build_sources.validate_tag("../escape")

    def test_private_selection(self) -> None:
        class Args:
            all = False
            group = "private"
            include_private_camera = True
            private_camera_root = None

        args = Args()
        registry = build_sources.lanes()
        self.assertEqual(build_sources.selected_lanes(args, registry), ["camera-from-persist"])
        args.private_camera_root = ROOT
        self.assertEqual(build_sources.selected_lanes(args, registry), ["camera-backend", "camera-service"])
        args.group = None
        args.lanes = ["camera-from-persist"]
        with self.assertRaises(ValueError):
            build_sources.selected_lanes(args, registry)

    def test_no_private_lane_in_default_all(self) -> None:
        class Args:
            all = True
            group = None
            lanes = None
            include_private_camera = False

        selected = build_sources.selected_lanes(Args(), build_sources.lanes())
        self.assertNotIn("camera-backend", selected)
        self.assertNotIn("camera-service", selected)
        self.assertNotIn("camera-from-persist", selected)
        self.assertIn("mrengine", selected)


if __name__ == "__main__":
    unittest.main()
