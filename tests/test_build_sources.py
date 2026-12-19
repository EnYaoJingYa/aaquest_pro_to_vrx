"""Unit checks for the unified source-build lane registry."""

from __future__ import annotations

from pathlib import Path
from contextlib import redirect_stdout
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_sources", ROOT / "tools/build_sources.py")
build_sources = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = build_sources
SPEC.loader.exec_module(build_sources)


class SourceBuildTests(unittest.TestCase):
    def test_run_receipt_and_failed_build(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch.object(build_sources, "ROOT", Path(folder)):
            script = Path(folder) / build_sources.lanes()["camera-profile"].script
            script.parent.mkdir(parents=True)
            script.write_bytes(b"# recipe")
            for code in (0, 1):
                tag = f"build-{code}"
                stdout = io.StringIO()
                finished = subprocess.CompletedProcess([], code, None, "")
                with patch.object(build_sources.subprocess, "run", return_value=finished), redirect_stdout(stdout):
                    rc = build_sources.main(["--lanes", "camera-profile", "--run-name", tag])
                self.assertEqual(rc, code)
                result = Path(folder) / "out/source_build" / tag / "result.json"
                self.assertEqual(result.exists(), code == 0)
                if code == 0:
                    row = json.loads(result.read_text("utf-8"))
                    self.assertEqual(row, json.loads(stdout.getvalue().splitlines()[-1]))
                    self.assertEqual(row["lanes"][0]["exit_code"], 0)
                    self.assertEqual(row["lanes"][0]["script_sha256"],
                                     build_sources.hashlib.sha256(script.read_bytes()).hexdigest())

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

    def test_system_b_uses_only_current_run(self) -> None:
        class Args:
            all = False
            group = None
            lanes = ["system-b"]

        self.assertEqual(build_sources.selected_lanes(Args(), build_sources.lanes()),
                         ["system-v2", "system-services-jar", "system-art", "system-b"])
        art, _ = build_sources.command_for("system-art", "test", ROOT, None, None)
        writer, _ = build_sources.command_for("system-b", "test", ROOT, None, None)
        self.assertEqual(art[art.index("--output") + 1], writer[writer.index("--art-runs") + 1])
        self.assertEqual(art[art.index("--jar") + 1], writer[writer.index("--jar") + 1])
        self.assertNotIn("--component", art)
        self.assertEqual(Path(writer[writer.index("--system-v2") + 1]),
                         ROOT / "out/system_v2/source-test/system.v2.img")

    def test_five_b_partition_dependencies(self) -> None:
        class Args:
            all = False
            group = None
            lanes = ["product", "vendor-b", "odm-b", "system-b", "system-ext-b"]
            private_camera_root = None

        registry = build_sources.lanes()
        required = build_sources.selected_lanes(Args(), registry)
        self.assertEqual(required.count("system-art"), 1)
        self.assertEqual(required.count("camera-from-persist"), 1)
        self.assertNotIn("camera-backend", required)
        for name in required:
            for dep in registry[name].depends_on:
                self.assertLess(required.index(dep), required.index(name))
        self.assertEqual(required.count("pose-gateway-v32"), 1)
        writer, _ = build_sources.command_for("system-ext-b", "test", ROOT, ROOT, None)
        self.assertNotIn("--pose-apk", writer)
        gateway, _ = build_sources.command_for("pose-gateway-v32", "test", ROOT, ROOT, None)
        self.assertEqual(Path(gateway[gateway.index("--output-dir") + 1]), ROOT / "pose-gateway-v32")
        self.assertEqual(Path(writer[writer.index("--art") + 1]), ROOT / "out/system_art/source-test")
        for arg in ("--camera", "--run", "--earlier", "--pose-run"):
            self.assertEqual(writer[writer.index(arg) + 1], "test")
        with self.assertRaises(ValueError):
            build_sources.command_for("system-ext-b", "test", ROOT, None, None)
        args = Args()
        args.private_camera_root = ROOT
        with self.assertRaises(ValueError):
            build_sources.selected_lanes(args, registry)

    def test_pose_binding_before_compile(self) -> None:
        with self.assertRaisesRegex(ValueError, "PoseGateway"):
            build_sources.approved_pose(Path("out/reference/pose-gateway.apk"))
        with patch.object(build_sources.staging, "_local_pose_prebuilt_binding", return_value=(True, None)) as check:
            approved = build_sources.approved_pose(Path("inputs/blobs/approved/test.apk"))
            self.assertTrue(approved.is_absolute())
            check.assert_called_once_with(str(approved), True)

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
