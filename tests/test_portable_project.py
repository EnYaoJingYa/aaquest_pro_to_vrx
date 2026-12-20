"""Relocation regression tests. Never inspect a real device, firmware or calibration."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_sources as driver
import collect_research as research


class PortableProjectTests(unittest.TestCase):
    def test_camera_namespace(self):
        self.assertEqual(driver.camera_destination("cam-1"), ROOT / "out/camera/aaquest_camera_cam-1")
        for bad in ("", "X", "..", "c/aa", "d:\\tmp"):
            with self.assertRaises(ValueError):
                driver.camera_destination(bad)

    def test_publish_preserves_existing_directory(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp, patch.object(driver, "ROOT", Path(tmp) / "repo"):
            target = driver.camera_destination("cam-1")
            target.mkdir(parents=True)
            external = target.with_name("stage-" + target.name)
            external.mkdir()
            (external / "receipt.json").write_text('{"run":"cam-1"}')
            with patch.object(driver.staging, "_owner_acl"):
                with self.assertRaisesRegex(ValueError, "Conflicting"):
                    driver.publish_camera("cam-1")
                self.assertTrue(external.is_dir())

    def test_historical_prefix_resolution(self):
        original = Path("analysis_quest/rom_v74_vrx/debug_v306_headtracker_20261216")
        moved = Path("_archive/rom/observations") / original.name
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            workspace = Path(tmp)
            sub = original / "sub" / "sample.txt"
            with patch.object(research, "archived_sources", return_value={original: moved}):
                self.assertEqual(research.import_base(workspace, sub),
                                 workspace / moved / "sub" / "sample.txt")

    def test_recipe_hashes_after_path_change(self):
        helper = ROOT / "src/system_recovery/build_stock_ui_subset.py"
        targets = {
            ROOT / "tests/package_validation/measure_readback_b_base.py": ["recipes/images/system_composer/build_system_composer.py"],
            helper: ["recipes/images/system_composer/build_system_composer.py",
                     "src/system_recovery/imu_stock_link_inputs/verify_imu_link_inputs.py", "src/system_recovery/imu_library/build_imu_library.py"],
            ROOT / "recipes/images/system_vndk/build_system_vndk.py": ["recipes/images/system_overlay/build_system_overlay.py"],
            ROOT / "recipes/images/system_composer/build_system_composer.py": ["recipes/images/system_overlay/build_system_overlay.py"],
        }
        for source, consumers in targets.items():
            expected = hashlib.sha256(source.read_bytes()).hexdigest()
            for consumer in consumers:
                self.assertIn(expected, (ROOT / consumer).read_text("utf-8"), consumer)


if __name__ == "__main__":
    unittest.main()
