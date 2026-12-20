"""Synthetic unit checks: no ROM, device, proprietary binary or network required."""
from __future__ import annotations
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("offline_components", ROOT / "tools/build_offline_components.py")
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=os.environ.get("TEMP"))
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def make(self, name, content=b"fictional input"):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        return p

    def test_canonical_relative(self):
        self.assertEqual(driver.relative_path("src/odm/hello.cpp"), "src/odm/hello.cpp")

    def test_escapes_rejected(self):
        for path in ("../file", "a/../../b", "/tmp/x", "C:/x", "//host/share", r"a\b", "a:ads", "", "a//b", "a/./b"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                driver.relative_path(path)

    def test_aliases_rejected(self):
        for path in ("a/CON", "NUL.txt", "a/PRN.log", "a/file.", "a/file ", "a/COM1"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                driver.relative_path(path)

    def test_missing_file_rejected(self):
        with self.assertRaises(ValueError):
            driver.file_at(self.root, "missing")

    def test_directory_not_regular_file(self):
        (self.root / "folder").mkdir()
        with self.assertRaises(ValueError):
            driver.file_at(self.root, "folder")

    def test_ancestor_reparse_rejected(self):
        fake = mock.Mock(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
        with mock.patch.object(Path, "lstat", return_value=fake), self.assertRaises(ValueError):
            driver.no_links(self.root / "a/file")

    def test_existing_output_rejected(self):
        driver.make_run(self.root, "run-fixture")
        with self.assertRaises(ValueError):
            driver.make_run(self.root, "run-fixture")

    def test_run_names_restricted(self):
        for name in ("../outside", "run-../x", "RUN-test", "run-", "c:/out"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                driver.make_run(self.root, name)

    def test_fresh_root_position(self):
        output = driver.make_run(self.root, "run-one")
        self.assertEqual(output, self.root / "out/independent_build/run-one")

    def test_pinned_copy(self):
        original = self.make("src/fake.cpp")
        row = {"path": "src/fake.cpp", **driver.identity(original)}
        project = self.root / "out/independent_build/test/project"
        driver.stage_inputs(self.root, project, [row])
        self.assertEqual(driver.identity(project / row["path"]), driver.identity(original))
        self.assertNotEqual(original.stat().st_ino, (project / row["path"]).stat().st_ino)

    def test_reviewed_checkout_lines_copy_to_exact_original_pin(self):
        for index, (before, reviewed) in enumerate(((b"a\r\nb\r\n", b"a\nb\n"),
                                                   (b"a\nb\n", b"a\r\nb\r\n"))):
            source = self.make("src/odm/clocks/fixture.cpp", before)
            import hashlib
            row = {"path": "src/odm/clocks/fixture.cpp", "bytes": len(reviewed),
                   "sha256": hashlib.sha256(reviewed).hexdigest()}
            project = self.root / f"out/independent_build/text-{index}"
            driver.stage_inputs(self.root, project, [row])
            self.assertEqual((project / row["path"]).read_bytes(), reviewed)
            self.assertEqual(source.read_bytes(), before)

    def test_tool_crlf_is_not_normalized(self):
        original = self.make("toolchain/local/fixture.py", b"a\nb\n")
        row = {"path": "toolchain/local/fixture.py", **driver.identity(original)}
        original.write_bytes(b"a\r\nb\r\n")
        with self.assertRaises(ValueError):
            driver.stage_inputs(self.root, self.root / "project", [row])

    def test_mixed_checkout_lines_rejected(self):
        with self.assertRaises(ValueError):
            driver.normalize_lines(b"a\nb\r\n")

    def test_crlf_catalog_is_same_canonical_digest(self):
        expected = (ROOT / driver.CATALOG_PATH).read_bytes()
        checked_out = driver.normalize_lines(expected).replace(b"\n", b"\r\n")
        self.make(driver.CATALOG_PATH, checked_out)
        self.assertEqual(driver.load_catalog(self.root), driver.load_catalog(ROOT))

    def test_changed_input_cannot_stage(self):
        original = self.make("src/fake.cpp")
        row = {"path": "src/fake.cpp", **driver.identity(original)}
        original.write_bytes(b"changed")
        project = self.root / "out/independent_build/test/project"
        with self.assertRaises(ValueError):
            driver.stage_inputs(self.root, project, [row])
        self.assertFalse((project / row["path"]).exists())

    def test_report_not_overwritten(self):
        path = self.root / "result.json"
        driver.write_json(path, {"first": True})
        with self.assertRaises(FileExistsError):
            driver.write_json(path, {"second": True})

    def test_catalog_requires_exact_digest(self):
        self.make(driver.CATALOG_PATH, b'{}')
        with self.assertRaises(ValueError):
            driver.load_catalog(self.root)

    def test_component_scripts_match_the_reviewed_catalog(self):
        catalog = driver.load_catalog(ROOT)
        for name, target in driver.BUILDS.items():
            with self.subTest(target=name):
                row = next(r for r in catalog["targets"][name] if r["path"] == target["script"])
                path = ROOT / row["path"]
                self.assertEqual(driver.stage_bytes(path, row), path.read_bytes())
                self.assertEqual(driver.identity(path)["sha256"], target["script_sha256"])

    def test_immutable_catalog_contains_only_baselines(self):
        catalog = driver.load_catalog(ROOT)
        for target, rows in catalog["targets"].items():
            self.assertEqual(len(rows), len({r["path"].casefold() for r in rows}))
            for row in rows:
                if row["path"].endswith(".img"):
                    self.assertEqual(row["sha256"], driver.ORIGINAL_IMAGES[row["path"]])
                self.assertNotIn("readback", row["path"].lower())
                self.assertNotIn("v365_reference", row["path"])
                self.assertFalse(row["path"].startswith("out/"))
        self.assertNotIn("system_ext", catalog["targets"])

    def test_full_request_never_passes_on_components(self):
        results = [{"status": "component_build_passed_not_release"}] * 3
        self.assertEqual(driver.outcome("full", results), ("components_built_full_build_blocked", 2))

    def test_components_have_separate_success(self):
        self.assertEqual(driver.outcome("components", [{"status": "component_build_passed_not_release"}]),
                         ("components_built_not_release", 0))

    def test_failed_or_empty_run_fails(self):
        for rows in ([], [{"status": "failed"}], [{"status": "running"}], [{"status": "passed"}]):
            self.assertEqual(driver.outcome("full", rows)[1], 1)

    def test_missing_artifact_rejected_even_if_report_says_pass(self):
        self.make("out/odm/clocks-local-driver/verification.json", b'{"status":"source_build_passed"}')
        with self.assertRaises(ValueError):
            driver.validate_result(self.root, "clocks")

    def test_wrong_artifact_rejected(self):
        self.make(driver.BUILDS["clocks"]["artifact"], b"old output")
        with self.assertRaises(ValueError):
            driver.validate_result(self.root, "clocks")

    def test_receipt_cannot_claim_device_execution(self):
        artifact = self.make("test.bin", b"fresh synthetic artifact")
        spec = {"artifact": "test.bin", "receipt": "test.json", **driver.identity(artifact)}
        self.make("test.json", json.dumps({"status": "source_build_passed", "device_run": True,
                  **driver.identity(artifact)}).encode())
        with mock.patch.dict(driver.BUILDS, {"fixture": spec}), self.assertRaises(ValueError):
            driver.validate_result(self.root, "fixture")

    def test_valid_synthetic_receipt_still_not_independent(self):
        artifact = self.make("test.bin", b"fresh synthetic artifact")
        spec = {"artifact": "test.bin", "receipt": "test.json", **driver.identity(artifact)}
        self.make("test.json", json.dumps({"status": "source_build_passed", "device_run": False,
                  **driver.identity(artifact)}).encode())
        with mock.patch.dict(driver.BUILDS, {"fixture": spec}):
            result = driver.validate_result(self.root, "fixture")
        self.assertIs(result["independent_acceptance"], False)
        self.assertIs(result["full_partition_verified"], False)

    def test_environment_strips_injection(self):
        with mock.patch.dict(os.environ, {"PYTHONPATH": "unexpected", "CL": "unexpected", "HTTP_PROXY": "unexpected"}):
            env = driver.clean_environment(self.root / "temp")
        self.assertNotIn("PYTHONPATH", env)
        self.assertNotIn("CL", env)
        self.assertNotIn("HTTP_PROXY", env)
        self.assertEqual(env["PYTHONNOUSERSITE"], "1")

    def test_no_publish_or_arbitrary_recipe_switch(self):
        for argv in (["--publish"], ["--recipe", "arbitrary.py"], ["--reference", "readback.img"]):
            with self.subTest(argv=argv), mock.patch.object(sys, "stderr"), self.assertRaises(SystemExit) as error:
                driver.main(argv)
            self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
