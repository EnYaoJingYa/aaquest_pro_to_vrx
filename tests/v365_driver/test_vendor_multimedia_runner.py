"""Synthetic integration checks for the optional original VENDOR multimedia lane."""
import contextlib
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).absolute().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import build_vrx_recovery as runner


class MultimediaLaneTests(unittest.TestCase):
    def test_component_only_and_never_dispatches_reference_verifier(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with (patch.object(runner, "ROOT", root),
                  patch.object(runner, "run_lane", return_value={"status": "mock-pass"}) as run,
                  contextlib.redirect_stderr(io.StringIO())):
                name = runner.VENDOR_MULTIMEDIA_LANE
                self.assertNotIn(name, runner.recipes("media"))
                with self.assertRaises(SystemExit):
                    runner.main(["--mode", "full", "--lanes", name])
                run.assert_not_called()
                self.assertEqual(runner.main(["--mode", "components", "--lanes", name,
                                              "--run-name", "media"]), 0)
            run.assert_called_once()
            _, name, (script, args, receipt, expected) = run.call_args.args
            self.assertEqual(name, "vendor-multimedia")
            self.assertEqual(script, "recipes/images/vendor_multimedia/build_vendor_multimedia.py")
            self.assertEqual(args, ["--run-name", "media"])
            self.assertEqual(receipt, "out/vendor-multimedia-media/result.json")
            self.assertEqual(expected, runner.VENDOR_MULTIMEDIA_STATUS)
            result = json.loads((root/"out/recovery_runs/media/result.json").read_text())
            self.assertFalse(result["complete_rom"])
            self.assertFalse(result["package_created"])
            self.assertFalse(result["readback_as_build_input"])

    def fixture(self, root):
        path = root/"out/vendor-multimedia-media"/runner.VENDOR_MULTIMEDIA_ARCHIVE
        path.parent.mkdir(parents=True)
        payload = b"synthetic archive identity only; no original or current image"
        path.write_bytes(payload)
        digest = sha256(payload).hexdigest()
        receipt = {"status": runner.VENDOR_MULTIMEDIA_STATUS, "file_count": 9, "archive": str(path),
                   "archive_sha256": digest, "original_vendor_sha256": runner.VENDOR_MULTIMEDIA_ORIGINAL_SHA,
                   "flashable": False, "full_vendor": False, "manual_readback_used": False,
                   "device_touched": False, "release": False}
        return path,digest,receipt

    def test_exact_receipt_hash_path_count_origin_and_flags(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path,digest,receipt = self.fixture(root)
            out = root/"out/recovery_runs/media"
            with patch.object(runner,"ROOT",root),patch.object(runner,"VENDOR_MULTIMEDIA_SHA",digest):
                self.assertEqual(runner.vendor_multimedia_receipt(out,receipt)["artifact_sha256"],digest)
                mutate = {"status":"wrong", "file_count":9.0, "archive":str(root/"wrong.tar"),
                          "archive_sha256":"0"*64, "original_vendor_sha256":"0"*64, "release":True,
                          "manual_readback_used":True, "device_touched":None, "full_vendor":True, "flashable":1}
                for field,bad_value in mutate.items():
                    with self.subTest(field=field),self.assertRaises(ValueError):
                        runner.vendor_multimedia_receipt(out,{**receipt,field:bad_value})
                path.write_bytes(b"x"*path.stat().st_size)
                with self.assertRaises(ValueError):
                    runner.vendor_multimedia_receipt(out,receipt)

    def test_child_nonzero_cannot_publish_component(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(runner,"ROOT",root):
                name = runner.VENDOR_MULTIMEDIA_LANE
                step = runner.optional_recipes("media")[name]
                script = root/step[0]
                script.parent.mkdir(parents=True)
                script.write_text("# never executed\n")
                output = root/"out/recovery_runs/media"
                output.mkdir(parents=True)
                with patch.object(runner.subprocess,"run",return_value=runner.subprocess.CompletedProcess([],7)):
                    result = runner.run_lane(output,name,step)
                self.assertEqual(result["status"],"failed")
                self.assertEqual(result["exit_code"],7)
                self.assertNotIn("artifact",result)

    def test_successful_child_still_needs_a_fresh_pinned_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            asset,digest,receipt = self.fixture(root)
            output = root/"out/recovery_runs/media"
            output.mkdir(parents=True)
            with patch.object(runner,"ROOT",root),patch.object(runner,"VENDOR_MULTIMEDIA_SHA",digest):
                name = runner.VENDOR_MULTIMEDIA_LANE
                step = runner.optional_recipes("media")[name]
                script = root/step[0]
                script.parent.mkdir(parents=True)
                script.write_text("# never executed\n")
                def child(*_args,**_kw):
                    (root/step[2]).write_text(json.dumps(receipt))
                    return runner.subprocess.CompletedProcess([],0)
                with patch.object(runner.subprocess,"run",side_effect=child):
                    result = runner.run_lane(output,name,step)
                self.assertEqual(result["status"],runner.VENDOR_MULTIMEDIA_STATUS)
                self.assertEqual(result["artifact_sha256"],digest)
                self.assertEqual(root/result["artifact"],asset)
                with patch.object(runner.subprocess,"run") as process:
                    second = runner.run_lane(output,name,step)
                    process.assert_not_called()
                self.assertEqual(second["status"],"failed")
                self.assertIn("previous receipt",second["error"])


if __name__ == "__main__":
    unittest.main()
