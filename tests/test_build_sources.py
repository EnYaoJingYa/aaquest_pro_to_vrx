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
    def test_controller_entry_points_require_registration(self) -> None:
        dev, _ = build_sources.command_for("controller-registered", "test", ROOT, None, None)
        self.assertNotIn("controller-scaffold", build_sources.lanes())
        self.assertIn("--local-deps", dev)
        self.assertNotIn("--match-target", dev)
        self.assertEqual(dev[-1], "aligned-test")

    def test_plan_expands_dependencies_without_writing(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT) as folder, patch.object(build_sources, "ROOT", Path(folder)):
            stdout = io.StringIO()
            with patch.object(build_sources.subprocess, "run") as run, redirect_stdout(stdout):
                rc = build_sources.main(["--plan", "--lanes", "system-ext-b", "system-b"])
            self.assertEqual(rc, 0)
            run.assert_not_called()
            self.assertFalse(list(Path(folder).iterdir()))
            ordered = []
            for row in json.loads(stdout.getvalue()):
                self.assertTrue(set(row["depends_on"]).issubset(ordered))
                self.assertNotIn(row["lane"], ordered)
                ordered.append(row["lane"])
            self.assertIn("controller-registered", ordered)
            self.assertNotIn("controller-scaffold", ordered)
            for name in ("system-base", "pose-gateway", "camera-from-persist", "system-b", "system-ext-b"):
                self.assertIn(name, ordered)

    def test_display_inputs_are_shared_by_odm_and_firmware(self):
        registry = build_sources.lanes()
        for target in ("firmware", "firmware-stock", "super-a", "super-b"):
            self.assertEqual(registry[target].depends_on.count("odm-b"), 1)
        for lane in ("odm-xr-apex", "odm-b"):
            command, _ = build_sources.command_for(lane, "test", ROOT, ROOT, None)
            for slot in "ab":
                flag = "--vrx-dtbo-" + slot
                self.assertEqual(command.count(flag), 1)
                self.assertEqual(command[command.index(flag) + 1],
                                 f"inputs/vrx_1154/partitions/dtbo_{slot}.img")

    def test_plan_rejects_bad_selections(self) -> None:
        for names in (["unknown"], ["system-b", "system-b"], ["system-ext-b", "camera-service"]):
            with self.subTest(names=names), redirect_stdout(io.StringIO()):
                self.assertEqual(build_sources.main(["--plan", "--lanes", *names]), 2)

    def test_source_catalog_covers_registered_recipes(self) -> None:
        registry = build_sources.lanes()
        catalog = build_sources.script_catalog(registry)
        by_name = {row["script"]: row["usage"] for row in catalog}
        self.assertEqual(len(catalog), len(by_name))
        self.assertIn("vrx.ps1", by_name)
        for lane in registry.values():
            self.assertIn(lane.lane_id, by_name[lane.script])
        self.assertIn("直接执行", by_name["src/system_recovery/imu_startup_rate/test_imu_startup_rate.py"])
        for key, usage in by_name.items():
            self.assertNotIn("尚未登记", usage, key)
            self.assertIn(key.split("/")[0], ("vrx.ps1", "tools", "src", "recipes", "tests"))

    def test_development_directories_are_named_by_function(self) -> None:
        for parent in ("src", "recipes", "tests", "tools", "docs", "manifests"):
            for folder in (ROOT / parent).rglob("*"):
                if not folder.is_dir() or folder.name in {"__pycache__", ".pytest_cache"}:
                    continue
                with self.subTest(folder=folder.relative_to(ROOT).as_posix()):
                    self.assertRegex(folder.name, r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
                    self.assertNotRegex(folder.name, r"(?:^|_)(?:v\d+|build\d+|20\d{6})(?:_|$)")

    def test_script_names_are_distinct_and_descriptive(self) -> None:
        catalog = build_sources.script_catalog(build_sources.lanes())
        seen = {}
        for row in catalog:
            path = Path(row["script"])
            with self.subTest(script=row["script"]):
                self.assertNotIn(path.name.casefold(), seen, seen.get(path.name.casefold()))
                seen[path.name.casefold()] = row["script"]
                if path.name == "vrx.ps1":
                    continue
                self.assertRegex(path.name, r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+\.(?:py|ps1|sh)$")
                self.assertNotRegex(path.stem, r"(?:^|_)(?:v\d+|20\d{6})(?:_|$)")
                self.assertNotIn(path.stem, {"test_build", "test_run", "test_verify", "test_driver"})

    def test_art_backend_selection_never_leaks_to_other_lanes(self):
        names = ("system-base", "system-services-jar", "system-art", "system-b")
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp, patch.object(build_sources, "ROOT", Path(tmp)):
            for name in names:
                script = Path(tmp) / build_sources.lanes()[name].script
                script.parent.mkdir(parents=True, exist_ok=True)
                script.write_bytes(b"# no device access")
            for backend in ("windows", "quest"):
                done = subprocess.CompletedProcess([], 0, "", "")
                with patch.object(build_sources.subprocess, "run", return_value=done) as run, redirect_stdout(io.StringIO()):
                    status = build_sources.main(["--lanes", "system-b", "--sdk-root", tmp,
                                                 "--run-name", backend, "--art-backend", backend])
                self.assertEqual(status, 0)
                self.assertEqual(len(run.call_args_list), len(names))
                for call, name in zip(run.call_args_list, names, strict=True):
                    command = call.args[0]
                    self.assertIn(build_sources.lanes()[name].script, command)
                    self.assertEqual("--quest" in command, name == "system-art" and backend == "quest")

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
                         ["system-base", "system-services-jar", "system-art", "system-b"])
        art, _ = build_sources.command_for("system-art", "test", ROOT, None, None)
        writer, _ = build_sources.command_for("system-b", "test", ROOT, None, None)
        self.assertEqual(art[art.index("--output") + 1], writer[writer.index("--art-runs") + 1])
        self.assertEqual(art[art.index("--jar") + 1], writer[writer.index("--jar") + 1])
        self.assertNotIn("--component", art)
        self.assertEqual(Path(writer[writer.index("--system-base") + 1]),
                         ROOT / "out/system_base/source-test/system.base.img")

    def test_five_b_partition_dependencies(self) -> None:
        class Args:
            all = False
            group = None
            lanes = ["product-b", "vendor-b", "odm-b", "system-b", "system-ext-b"]
            private_camera_root = None

        registry = build_sources.lanes()
        required = build_sources.selected_lanes(Args(), registry)
        self.assertEqual(required.count("system-art"), 1)
        self.assertEqual(required.count("camera-from-persist"), 1)
        self.assertNotIn("camera-backend", required)
        for name in required:
            for dep in registry[name].depends_on:
                self.assertLess(required.index(dep), required.index(name))
        self.assertEqual(required.count("pose-gateway"), 1)
        writer, _ = build_sources.command_for("system-ext-b", "test", ROOT, ROOT, None)
        self.assertNotIn("--pose-apk", writer)
        gateway, _ = build_sources.command_for("pose-gateway", "test", ROOT, ROOT, None)
        self.assertEqual(Path(gateway[gateway.index("--output-dir") + 1]), ROOT / "pose-gateway")
        self.assertEqual(Path(writer[writer.index("--art") + 1]), ROOT / "out/system_art/source-test")
        for arg in ("--camera", "--run", "--earlier", "--pose-run"):
            self.assertEqual(writer[writer.index(arg) + 1], "test")
        self.assertNotIn("--sdk-root", writer)
        self.assertEqual(build_sources.command_for("system-ext-b", "test", ROOT, None, None)[0], writer)
        with self.assertRaises(ValueError):
            build_sources.command_for("system-ext-b", "test", ROOT, ROOT, ROOT)
        args = Args()
        args.private_camera_root = ROOT
        with self.assertRaises(ValueError):
            build_sources.selected_lanes(args, registry)

    def test_pose_gateway_built_from_current_sources(self) -> None:
        command, _ = build_sources.command_for("pose-gateway", "test", ROOT, ROOT, None)
        self.assertTrue(any(arg.endswith("build_pose_gateway.py") for arg in command))
        self.assertFalse(any(arg.endswith(".apk") for arg in command))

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
