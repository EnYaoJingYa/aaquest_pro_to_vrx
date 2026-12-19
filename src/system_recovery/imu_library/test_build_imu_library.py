"""Unit checks for the standalone IMU component's build boundaries."""

from pathlib import Path
from unittest import TestCase

import build_imu_library as recipe


class ImuBuildTest(TestCase):
    def test_pinned_source_inputs_are_complete(self):
        sources, aidl = recipe.read_pinned_inputs()
        self.assertEqual(len(sources), 16)
        self.assertEqual(len(aidl), 2)
        self.assertIn("vrx_meta_camera_calibration.cpp", sources)
        self.assertNotIn("vrx_meta_imu_service.cpp", sources)

    def test_command_preserves_all_seven_units_and_last_required_unit(self):
        path = Path("unused")
        command = recipe.shared_command(path, path, path, path, [], path / recipe.SONAME)
        names = [arg.name for arg in command if isinstance(arg, Path) and arg.suffix == ".cpp"]
        self.assertEqual(names, list(recipe.TRANSLATION_UNITS))
        self.assertEqual(names[-1], "vrx_meta_camera_calibration.cpp")
        self.assertIn(f"-fmacro-prefix-map={path.as_posix()}={recipe.SDK_DIAGNOSTIC_PREFIX}", command)
        self.assertIn("-Wl,--no-undefined", command)
        self.assertIn("-Wl,-soname,libvrx_meta_imu.so", command)

    def test_run_id_cannot_escape_output_root(self):
        for value in ("", ".", "..", "../outside", r"folder\outside", "C:outside"):
            with self.subTest(value=value), self.assertRaises(recipe.BuildError):
                recipe.run_path(value)
        result = recipe.run_path("independent-01")
        self.assertEqual(result.relative_to(recipe.PROJECT).as_posix(), "out/system_recovery/imu/independent-01")

    def test_target_binds_only_this_component(self):
        self.assertEqual(recipe.TARGET_SIZE, 226560)
        self.assertEqual(len(recipe.TARGET_SHA), 64)
        self.assertEqual(recipe.SONAME, "libvrx_meta_imu.so")
