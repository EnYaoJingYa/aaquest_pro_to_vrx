"""Offline checks for gateway source locks and optional independent build outputs."""

from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_pose_gateway as gateway

LANE = "pose-gateway"


class GatewayTests(unittest.TestCase):
    """Check the component without running a compiler or accessing credentials."""

    def test_sources(self) -> None:
        sources = gateway.source_hashes()
        self.assertEqual(len(sources), 7)
        self.assertIn("src/system_ext/pose_gateway/java/ControllerPairActivity.java", sources)
        self.assertEqual(len([p for p in sources if p.endswith(".java")]), 3)
        self.assertEqual(len([p for p in sources if p.endswith(".cpp")]), 0)
        for relative, pin in sources.items():
            path = gateway.ROOT / relative
            self.assertTrue(path.resolve().is_relative_to(gateway.ROOT / "src"))
            self.assertIn(path.suffix, (".java", ".cpp", ".h", ".xml", ".py", ".json"))
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), pin)

    def test_source_change_rejected(self) -> None:
        original = gateway.digest

        def changed(path: Path) -> str:
            return "0" * 64 if path.name == "ControllerPairService.java" else original(path)

        with patch.object(gateway, "digest", changed), self.assertRaisesRegex(ValueError, "ControllerPairService"):
            gateway.source_hashes()

    def test_manifest(self) -> None:
        root = ElementTree.parse(gateway.HERE / "AndroidManifest.xml").getroot()
        attr = "{http://schemas.android.com/apk/res/android}"
        self.assertEqual(root.get("package"), "local.vrx.posegateway.v2")
        self.assertEqual(root.get(attr + "versionName"), "2.0.1")
        self.assertEqual(root.get(attr + "versionCode"), "35")
        self.assertEqual(root.find("application/activity").get(attr + "name"),
                         "local.vrx.bridge.ControllerPairActivity")
        self.assertEqual(root.find("application/service").get(attr + "name"), "local.vrx.bridge.ControllerPairService")
        receiver = root.find("application/receiver")
        self.assertEqual(receiver.get(attr + "name"), "local.vrx.bridge.ControllerPairBootReceiver")

    def test_output_confinement(self) -> None:
        for target in (gateway.ROOT / LANE, gateway.OUT / LANE, gateway.OUT / "source_build/test/wrong",
                       gateway.OUT / "source_build/test/../../test" / LANE):
            with self.subTest(target=target), self.assertRaises(ValueError):
                gateway._output(target)

    def test_only_pairing_permissions(self):
        root = ElementTree.parse(gateway.HERE / "AndroidManifest.xml").getroot()
        name = "{http://schemas.android.com/apk/res/android}name"
        self.assertEqual({node.get(name) for node in root.findall("uses-permission")},
                         {"android.permission.RECEIVE_BOOT_COMPLETED", "android.permission.FOREGROUND_SERVICE",
                          "android.permission.USE_FULL_SCREEN_INTENT"})
        self.assertIsNone(root.find("queries"))

    def test_reject_wrong_source_hash(self):
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            gateway._verify(gateway.HERE / "AndroidManifest.xml", "0" * 64)


def verify_pair(first: str, second: str) -> None:
    """Read back two fresh local outputs and verify every receipt and APK member pin."""
    checks = unittest.TestCase()
    sources = gateway.source_hashes()
    apks = []
    receipts = []
    for tag in (first, second):
        checks.assertTrue(tag.isascii() and tag.replace("-", "").isalnum(), "Expected a source build tag")
        directory = gateway.OUT / "source_build" / tag / LANE
        apk, receipt = directory / "pose-gateway.apk", directory / "receipt.json"
        for path in (apk, receipt):
            gateway._regular(path)
            checks.assertEqual(path.stat().st_nlink, 1)
        checks.assertGreater(apk.stat().st_size, 0)
        checks.assertLess(receipt.stat().st_size, 65536)
        row = json.loads(receipt.read_bytes())
        checks.assertEqual(row["status"], "pose_gateway_built")
        checks.assertEqual(row["sources"], sources)
        checks.assertEqual((row["artifact"], row["sha256"], row["bytes"]), (apk.name, gateway.digest(apk), apk.stat().st_size))
        checks.assertIs(row["signature_verified"], True)
        for key in ("readback_used_as_build_input", "historical_binary_used_as_build_input", "device_access"):
            checks.assertIs(row[key], False)
        with ZipFile(apk) as package:
            checks.assertIsNone(package.testzip())
            gateway.verify_ui(package)
            checks.assertEqual({n: package.getinfo(n).date_time for n in gateway.MEMBERS}, gateway.MEMBERS)
            members = {n: hashlib.sha256(package.read(n)).hexdigest() for n in gateway.MEMBERS}
            checks.assertTrue(package.read("classes.dex").startswith(b"dex\n"))
            checks.assertEqual(row["members"], members)
        apks.append(apk)
        receipts.append(receipt)
    checks.assertFalse(apks[0].parent.samefile(apks[1].parent))
    checks.assertFalse(apks[0].samefile(apks[1]))
    checks.assertFalse(receipts[0].samefile(receipts[1]))
    checks.assertTrue(apks[0].read_bytes() == apks[1].read_bytes(), "Different signed APK bytes")
    print(json.dumps({"status": "verified", "sha256": gateway.digest(apks[0]), "bytes": apks[0].stat().st_size, "runs": [first, second]}))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--pair"]:
        if len(sys.argv) != 4:
            sys.exit("Expected --pair FIRST_TAG SECOND_TAG")
        verify_pair(sys.argv[2], sys.argv[3])
    else:
        unittest.main()
