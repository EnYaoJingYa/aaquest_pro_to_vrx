"""Unit checks for the standalone IMU component's build boundaries."""

from pathlib import Path
from unittest import TestCase

import build


class ImuBuildTest(TestCase):
    def test_pinned_source_inputs_are_complete(self):
        sources, aidl = build.read_pinned_inputs()
        self.assertEqual(len(sources), 16)
        self.assertEqual(len(aidl), 2)
        self.assertIn("vrx_meta_camera_calibration.cpp", sources)
        self.assertNotIn("vrx_meta_imu_service.cpp", sources)

    def test_command_preserves_all_seven_units_and_last_required_unit(self):
        path = Path("unused")
        command = build.shared_command(path, path, path, path, [], path / build.SONAME)
        names = [arg.name for arg in command if isinstance(arg, Path) and arg.suffix == ".cpp"]
        self.assertEqual(names, list(build.TRANSLATION_UNITS))
        self.assertEqual(names[-1], "vrx_meta_camera_calibration.cpp")
        self.assertIn("-Wl,--no-undefined", command)
        self.assertIn("-Wl,-soname,libvrx_meta_imu.so", command)

    def test_run_id_cannot_escape_output_root(self):
        for value in ("", ".", "..", "../outside", r"folder\outside", "C:outside"):
            with self.subTest(value=value), self.assertRaises(build.BuildError):
                build.run_path(value)
        result = build.run_path("independent-01")
        self.assertEqual(result.relative_to(build.PROJECT).as_posix(), "out/system_recovery/imu_v336/independent-01")

    def test_target_binds_only_this_component(self):
        self.assertEqual(build.TARGET_SIZE, 226560)
        self.assertEqual(len(build.TARGET_SHA), 64)
        self.assertEqual(build.SONAME, "libvrx_meta_imu.so")
