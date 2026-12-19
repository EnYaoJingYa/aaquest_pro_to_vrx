"""Synthetic unit tests only; no ROM inputs or device are changed."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verify_package_images import PARTITIONS, main, verify_images


class ImageVerifierTests(unittest.TestCase):
    """Exercise failure-closed byte checks and unsupported-provenance flags."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="synthetic_", dir=HERE)
        self.root = Path(self.temporary.name)
        self.images = self.root / "images"
        self.images.mkdir()
        self.manifest_path = self.root / "manifest.json"
        self.manifest = {"version": "V365", "images": {}}
        for partition in PARTITIONS:
            data = f"synthetic fixture only: {partition}".encode()
            (self.images / f"{partition}.img").write_bytes(data)
            self.manifest["images"][partition] = {
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data),
            }
        self.save_manifest()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def save_manifest(self) -> None:
        self.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")

    def verify(self, images: Path | None = None) -> dict:
        return verify_images(self.manifest_path, images or self.images)

    def test_all_five_synthetic_images_match(self) -> None:
        result = self.verify()
        self.assertTrue(result["historical_byte_match"])
        self.assertEqual(result["status"], "historical_bytes_match_only")
        self.assertEqual(len(result["images"]), 5)

    def test_missing_one_is_failure(self) -> None:
        (self.images / "vendor.img").unlink()
        result = self.verify()
        self.assertFalse(result["historical_byte_match"])
        self.assertEqual(result["images"]["vendor"]["errors"], ["missing_regular_file"])

    def test_no_real_output_directory_is_failure(self) -> None:
        result = self.verify(self.root / "not_built")
        self.assertFalse(result["historical_byte_match"])
        self.assertTrue(all(not record["match"] for record in result["images"].values()))

    def test_same_length_tamper_fails_hash(self) -> None:
        path = self.images / "system.img"
        data = path.read_bytes()
        path.write_bytes(b"X" + data[1:])
        result = self.verify()
        self.assertFalse(result["historical_byte_match"])
        self.assertEqual(result["images"]["system"]["errors"], ["sha256_mismatch"])

    def test_different_size_fails_size_and_hash(self) -> None:
        with (self.images / "product.img").open("ab") as stream:
            stream.write(b"bad")
        errors = self.verify()["images"]["product"]["errors"]
        self.assertIn("size_mismatch", errors)
        self.assertIn("sha256_mismatch", errors)

    def test_copied_images_are_not_build_proof(self) -> None:
        copies = self.root / "copied"
        shutil.copytree(self.images, copies)
        result = self.verify(copies)
        self.assertTrue(result["historical_byte_match"])
        for key in ("fresh_source_build_verified", "factory_baseline_verified",
                    "factory_to_v365_install_verified", "super_layout_verified",
                    "function_and_performance_verified", "complete_delivery_verified"):
            self.assertFalse(result[key])
        self.assertEqual(result["on_device_state"], "unknown_not_read")

    def test_missing_manifest_partition_is_failure(self) -> None:
        del self.manifest["images"]["odm"]
        self.save_manifest()
        self.assertIn("manifest_invalid", self.verify()["errors"][0])

    def test_invalid_digest_is_failure(self) -> None:
        self.manifest["images"]["vendor"]["sha256"] = "not-a-hash"
        self.save_manifest()
        self.assertFalse(self.verify()["historical_byte_match"])

    def test_boolean_size_is_failure(self) -> None:
        self.manifest["images"]["vendor"]["size_bytes"] = True
        self.save_manifest()
        self.assertIn("manifest_invalid", self.verify()["errors"][0])

    def test_duplicate_json_keys_are_failure(self) -> None:
        self.manifest_path.write_text('{"version":"V365","version":"V365"}', encoding="utf-8")
        self.assertIn("Duplicate manifest key", self.verify()["errors"][0])

    def test_uppercase_hashes_supported(self) -> None:
        for record in self.manifest["images"].values():
            record["sha256"] = record["sha256"].upper()
        self.save_manifest()
        self.assertTrue(self.verify()["historical_byte_match"])

    def test_cli_return_code_and_no_file_mutation(self) -> None:
        before = {p.name: p.read_bytes() for p in self.images.iterdir()}
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = main(["--manifest", str(self.manifest_path), "--images-dir", str(self.images)])
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(output.getvalue())["fresh_source_build_verified"])
        after = {p.name: p.read_bytes() for p in self.images.iterdir()}
        self.assertEqual(before, after)
        with contextlib.redirect_stdout(io.StringIO()):
            code = main(["--manifest", str(self.manifest_path), "--images-dir", str(self.root / "absent")])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
