"""Prove the optional original-only QVR verifier never widens the 59-file scope."""
from contextlib import redirect_stderr
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

import check_vendor_baseline as baseline

LIB32 = "/lib/libqvrservice_client.qti.so"
LIB64 = "/lib64/libqvrservice_client.qti.so"
PIN32 = (195820, "10d231fe514f901811befea7c22f96e2fba294b378ae189f2fa64d42fb870b51")
PIN64 = (338496, "d7a7590b0be2d11b60b662e25a95c6d75cbbd53329e8394fdab79fcd1d53808e")
FIXTURE_SHA = "30fce8adbf3b7ec634f91603f1463198c0f634fe9a446ea3c9f35bb193197331"


class SyntheticFile:
    """A regular synthetic payload; never a device library or firmware file."""

    def __init__(self, data: bytes):
        self.data = data

    def open(self) -> BytesIO:
        return BytesIO(self.data)


class OriginalQvrClientsTests(unittest.TestCase):
    """Exercise exact path resolution, type, length and digest checks."""

    def run_reader(self, entries, lengths_and_digests=None):
        paths = []

        class SyntheticVolume:
            def __init__(self, stream):
                self.stream = stream

            def inode_at(self, path):
                paths.append(path)
                if path not in entries:
                    raise FileNotFoundError(path)
                return entries[path]

        module = types.ModuleType("ext4")
        module.Volume = SyntheticVolume
        inode = types.ModuleType("ext4.inode")
        inode.File = SyntheticFile
        with patch.dict(sys.modules, {"ext4": module, "ext4.inode": inode}):
            if lengths_and_digests is None:
                result = baseline._read_original_qvr_clients(BytesIO())
            else:
                # Only the supplied synthetic pin observations are mocked here;
                # other tests run the real hash function on a same-size bad file.
                with patch.object(baseline, "_stream_hash", side_effect=lengths_and_digests):
                    result = baseline._read_original_qvr_clients(BytesIO())
        self.assertEqual(paths, [LIB32, LIB64])
        return result

    def test_exact_pin_set_and_legacy_fixture_are_unchanged(self):
        fixture = Path(baseline.__file__).with_name(baseline.FIXTURE_NAME)
        self.assertEqual(sha256(fixture.read_bytes()).hexdigest(), FIXTURE_SHA)
        self.assertEqual(baseline.HARDWARE_FILE_COUNT, 59)
        self.assertEqual(baseline.HARDWARE_DIRECTORIES, ("/etc/vintf/", "/lib64/hw/", "/lib/hw/", "/bin/hw/"))
        self.assertEqual(baseline._ORIGINAL_QVR_CLIENTS, ((LIB32, *PIN32), (LIB64, *PIN64)))

    def test_two_exact_matches_and_no_extra_path_open(self):
        inputs = {LIB32: SyntheticFile(b"x"), LIB64: SyntheticFile(b"y"), "/lib/other.so": object()}
        self.assertEqual(self.run_reader(inputs, [PIN32, PIN64]), {"matches": 2, "expected": 2, "mismatches": []})

    def test_changed_path_is_missing_even_with_same_expected_bytes_elsewhere(self):
        inputs = {LIB32 + ".renamed": SyntheticFile(b"x"), LIB64: SyntheticFile(b"y")}
        result = self.run_reader(inputs, [PIN64])
        self.assertEqual(result["matches"], 1)
        self.assertEqual(result["mismatches"], [{"path": LIB32, "error": "missing"}])

    def test_length_mismatch_even_if_digest_is_the_pinned_one(self):
        inputs = {LIB32: SyntheticFile(b"x"), LIB64: SyntheticFile(b"y")}
        result = self.run_reader(inputs, [(PIN32[0] + 1, PIN32[1]), PIN64])
        self.assertEqual(result["matches"], 1)
        self.assertEqual(result["mismatches"][0]["error"], "content_mismatch")
        self.assertEqual(result["mismatches"][0]["bytes"], PIN32[0] + 1)

    def test_real_sha_rejects_same_length_mutation_and_nonfile(self):
        inputs = {LIB32: SyntheticFile(bytes(PIN32[0])), LIB64: object()}
        result = self.run_reader(inputs)
        self.assertEqual(result["matches"], 0)
        self.assertEqual(result["mismatches"][0]["bytes"], PIN32[0])
        self.assertEqual(result["mismatches"][0]["error"], "content_mismatch")
        self.assertNotEqual(result["mismatches"][0]["sha256"], PIN32[1])
        self.assertEqual(result["mismatches"][1], {"path": LIB64, "error": "not_regular_file"})

    def test_candidate_check_never_opens_an_image(self):
        args = ["not-opened.img", "--candidate", "not-opened2.img", "--check-original-qvr-clients"]
        with patch.object(baseline, "_check_image") as check, redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit) as stop:
                baseline.main(args)
            self.assertEqual(stop.exception.code, 2)
            check.assert_not_called()


if __name__ == "__main__":
    unittest.main()
