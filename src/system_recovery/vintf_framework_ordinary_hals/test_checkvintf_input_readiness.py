"""Synthetic readiness tests; no real manifest, image, or checker is opened."""

import contextlib
import hashlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checkvintf_input_readiness as readiness

RUN = "synthetic-single-candidate"
PIN = "a" * 64


def fixture() -> tuple[dict, dict]:
    """Supply metadata only, with a synthetic file-stat table."""
    sizes: dict[tuple[str, str], int] = {}

    def try_file(path: str, *, area: str = "bundle", size: int = 200, sha: str = PIN) -> dict:
        sizes[(area, path)] = size
        return {"path": path, "bytes": size, "sha256": sha, "candidate_id": RUN}

    descriptors = {}
    for part in readiness.PARTITIONS:
        path = f"{part}/etc/vintf/manifest.xml"
        manifest = (
            try_file(path, size=readiness.EXT_BYTES, sha=readiness.EXT_PIN)
            if part == "system_ext"
            else try_file(path)
        )
        descriptors[part] = {"manifest": manifest, "fragments": []}
    descriptors["system"]["fragments"] = [try_file("system/etc/vintf/manifest/runtime.xml")]
    args = {
        "schema": readiness.SCHEMA,
        "scope": readiness.SCOPE,
        "candidate_id": RUN,
        "partitions": descriptors,
        "matrices": {
            "framework": [try_file("system/etc/vintf/compatibility_matrix.6.xml")],
            "device": [try_file("vendor/etc/vintf/compatibility_matrix.xml")],
        },
        "properties": {
            key: {"value": val, "source_receipt_sha256": PIN, "candidate_id": RUN}
            for key, val in zip(readiness.PROPERTIES, (32, "", "synthetic-sku"))
        },
        "kernel": {
            "version": "5.4.123-fixture",
            "config": try_file("metadata/kernel.config"),
            "source_receipt_sha256": PIN,
            "candidate_id": RUN,
        },
        "apex": {
            "active_selection": try_file("apex/apex-info-list.xml"),
            "fragments": [],
            "source_receipt_sha256": PIN,
            "candidate_id": RUN,
        },
        "checker": {
            "host": readiness.WINDOWS_HOST,
            "build_id": "synthetic-host",
            "binary": try_file(readiness.CHECKER_PATH, area="project", size=2048),
        },
    }
    return args, sizes


def evaluate(
    value: dict, sizes: dict[tuple[str, str], int], *, linux_record=None
) -> tuple[dict, list[tuple[str, str]]]:
    """Record only requested stat lookups and return their fixture sizes."""
    probed: list[tuple[str, str]] = []

    def probe(scope: str, path: str) -> int:
        probed.append((scope, path))
        try:
            return sizes[(scope, path)]
        except KeyError as exc:
            raise FileNotFoundError from exc

    return readiness.check_bundle(value, RUN, probe, linux_record=linux_record), probed

def linux_fixture(*, source_kind: str = "ci", tag: str = "android-12.1.0_r8") -> tuple[dict, dict, bytes]:
    """Build only synthetic metadata for a future, unavailable Linux host."""
    args, files = fixture()
    del files[("project", readiness.CHECKER_PATH)]
    if source_kind == "ci":
        build_id = "123456"
        source = {
            "kind": "aosp_ci_otatools", "branch": "aosp-android12L-release", "ci_build_id": build_id,
            "target": "synthetic-target", "archive_sha256": PIN,
        }
        member = "bin/checkvintf"
    else:
        build_id = "synthetic-tag-build"
        source = {
            "kind": "aosp_tagged_host_build", "repo_manifest_sha256": PIN,
            "host_toolchain_sha256": PIN, "build_receipt_sha256": PIN,
        }
        member = "out/host/linux-x86/bin/checkvintf"
    data = json.dumps({
        "schema": readiness.LINUX_RECORD_SCHEMA, "host": readiness.LINUX_HOST, "release_tag": tag,
        "build_id": build_id, "source": source,
        "binary": {"member": member, "sha256": PIN, "bytes": 12345},
    }).encode()
    record = {"path": readiness.LINUX_RECORD, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
              "candidate_id": RUN}
    args["checker"] = {"host": readiness.LINUX_HOST, "build_id": build_id, "provenance": record}
    files[("bundle", readiness.LINUX_RECORD)] = len(data)
    return args, files, data


class InputsReadinessTests(unittest.TestCase):
    """Check only complete staging and rejection outcomes, never compatibility."""

    def test_complete_is_presence_not_compatibility(self) -> None:
        args, sizes = fixture()
        result, opened = evaluate(args, sizes)
        self.assertEqual(result["status"], "input_presence_only_content_unverified")
        self.assertEqual(result["errors"], [])
        self.assertIsNone(result["vintf_compatible"])
        self.assertFalse(result["checker_executed"])
        self.assertFalse(result["xml_contents_read"])
        self.assertFalse(result["declared_file_hashes_recomputed"])
        self.assertCountEqual(opened, sizes)

    def test_missing_each_partition_manifest_is_blocked(self) -> None:
        for partition in readiness.PARTITIONS:
            with self.subTest(partition=partition):
                args, sizes = fixture()
                del sizes[("bundle", f"{partition}/etc/vintf/manifest.xml")]
                result, _ = evaluate(args, sizes)
                self.assertEqual(result["status"], "blocked_inputs")
                self.assertIn(f"{partition}.manifest: missing or nonregular local file", result["errors"])

    def test_both_matrix_families_are_required(self) -> None:
        for family in ("framework", "device"):
            args, sizes = fixture()
            args["matrices"][family] = []
            result, _ = evaluate(args, sizes)
            self.assertEqual(result["status"], "blocked_inputs")

    def test_wrong_matrix_partition_is_not_probed(self) -> None:
        args, sizes = fixture()
        path = args["matrices"]["framework"][0]["path"] = "vendor/etc/vintf/compatibility_matrix.xml"
        result, calls = evaluate(args, sizes)
        self.assertTrue(any(e.startswith("matrices.framework") for e in result["errors"]))
        self.assertEqual(calls.count(("bundle", path)), 1)   # Legitimate device-matrix record only.

    def test_missing_release_metadata_is_blocked(self) -> None:
        for field in ("properties", "kernel", "apex", "checker"):
            args, sizes = fixture()
            args[field] = {}
            result, _ = evaluate(args, sizes)
            self.assertEqual(result["status"], "blocked_inputs")

    def test_absent_or_wrong_tool_is_blocked(self) -> None:
        args, sizes = fixture()
        del sizes[("project", readiness.CHECKER_PATH)]
        result, _ = evaluate(args, sizes)
        self.assertIn("checker.binary: missing or nonregular local file", result["errors"])
        args["checker"]["binary"]["path"] = "checkvintf.exe"
        result, opened = evaluate(args, sizes)
        self.assertIn("checker.binary: invalid or missing scoped file descriptor", result["errors"])
        self.assertNotIn(("project", "checkvintf.exe"), opened)

    def test_foreign_candidate_is_not_probed(self) -> None:
        args, sizes = fixture()
        entry = args["partitions"]["odm"]["manifest"]
        entry["candidate_id"] = "a-different-candidate"
        result, opened = evaluate(args, sizes)
        self.assertEqual(result["status"], "blocked_inputs")
        self.assertNotIn(("bundle", entry["path"]), opened)

    def test_aliased_path_is_not_probed(self) -> None:
        args, sizes = fixture()
        entry = args["partitions"]["system"]["fragments"][0]
        entry["path"] = "system/etc/vintf/manifest/../manifest.xml"
        self.assertEqual(evaluate(args, sizes)[0]["status"], "blocked_inputs")
        self.assertNotIn(("bundle", entry["path"]), evaluate(args, sizes)[1])

    def test_duplicate_path_is_blocked(self) -> None:
        args, sizes = fixture()
        entry = args["matrices"]["framework"][0]
        args["matrices"]["framework"].append(entry.copy())
        result, opened = evaluate(args, sizes)
        self.assertIn("matrices.framework[1]: duplicate path", result["errors"])
        self.assertEqual(opened.count(("bundle", entry["path"])), 1)

    def test_wrong_ordinary_system_ext_pin_is_blocked(self) -> None:
        args, sizes = fixture()
        args["partitions"]["system_ext"]["manifest"]["sha256"] = PIN
        result, _ = evaluate(args, sizes)
        self.assertIn("system_ext: declared manifest differs from the reviewed ordinary candidate", result["errors"])

    def test_declared_size_must_match_regular_file_stat(self) -> None:
        args, sizes = fixture()
        sizes[("bundle", "odm/etc/vintf/manifest.xml")] += 1
        result, _ = evaluate(args, sizes)
        self.assertIn("odm.manifest: file size differs from declared pin", result["errors"])

    def test_root_mismatch_never_probes(self) -> None:
        args, sizes = fixture()
        args["scope"] = "unrelated"
        result, calls = evaluate(args, sizes)
        self.assertEqual(result["status"], "blocked_inputs")
        self.assertEqual(calls, [])

    def test_duplicate_json_field_rejected(self) -> None:
        with self.assertRaisesRegex(readiness.InputError, "duplicate"):
            json.loads('{"schema": "one", "schema": "two"}', object_pairs_hook=readiness._json_pairs)

    def test_linux_record_requires_separate_opt_in(self) -> None:
        args, sizes, _ = linux_fixture()
        result, called = evaluate(args, sizes)
        self.assertEqual(result["status"], "blocked_inputs")
        self.assertTrue(any("separate authorization" in line for line in result["errors"]))
        self.assertNotIn(("bundle", readiness.LINUX_RECORD), called)

    def test_linux_ci_and_source_records_are_not_a_local_host(self) -> None:
        for kind in ("ci", "source"):
            with self.subTest(kind=kind):
                args, sizes, record = linux_fixture(source_kind=kind)
                result, called = evaluate(args, sizes, linux_record=lambda _: record)
                self.assertEqual(result["status"], "blocked_linux_host_availability_unverified")
                self.assertTrue(result["linux_provenance_record_pin_verified"])
                self.assertFalse(result["checker_host_availability_verified"])
                self.assertFalse(result["windows_checker_file_present"])
                self.assertFalse(result["checker_executed"])
                self.assertIsNone(result["vintf_compatible"])
                self.assertNotIn(("project", readiness.CHECKER_PATH), called)

    def test_linux_record_must_match_its_pin(self) -> None:
        args, sizes, data = linux_fixture()
        result, _ = evaluate(args, sizes, linux_record=lambda _: data.replace(b"123456", b"123457"))
        self.assertEqual(result["status"], "blocked_inputs")
        self.assertFalse(result["linux_provenance_record_pin_verified"])

    def test_linux_provenance_rejects_unrelated_android_release(self) -> None:
        args, sizes, data = linux_fixture(tag="android-16.0.0_r1")
        result, _ = evaluate(args, sizes, linux_record=lambda _: data)
        self.assertEqual(result["status"], "blocked_inputs")

    def test_linux_record_cannot_point_to_other_filename(self) -> None:
        args, sizes, _ = linux_fixture()
        args["checker"]["provenance"]["path"] = "metadata/other.json"

        def unsafe_read(_):
            raise AssertionError("unknown record would have been read")

        result, called = evaluate(args, sizes, linux_record=unsafe_read)
        self.assertEqual(result["status"], "blocked_inputs")
        self.assertNotIn(("bundle", "metadata/other.json"), called)

    def test_invalid_cli_name_never_consults_disk(self) -> None:
        with (
            patch.object(readiness, "_regular", side_effect=AssertionError("must not read")),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            readiness.main(["--bundle-id", "../outside"])


if __name__ == "__main__":
    unittest.main()
