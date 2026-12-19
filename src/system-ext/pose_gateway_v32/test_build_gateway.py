"""Offline checks for V32 source locks and optional independent build outputs."""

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
import build_gateway as gateway

PIN = "7355d76c25c7eb1a8ab3d4d0c755ad5c9e6d89dfded32b4e2451fab5cdb2f717"
DEX = "9772914a60a7237e6ef3dcc86a5f9917ece33ceeb89ac3c86e31517de6b4363d"
LANE = "pose-gateway-v32"


class GatewayTests(unittest.TestCase):
    """Check the component without running a compiler or accessing credentials."""

    def test_sources(self) -> None:
        sources = gateway.source_hashes()
        self.assertEqual(len(sources), 24)
        self.assertEqual(len([p for p in sources if p.endswith(".java")]), 8)
        self.assertEqual(len([p for p in sources if p.endswith(".cpp")]), 4)
        for relative, pin in sources.items():
            path = gateway.ROOT / relative
            self.assertTrue(path.resolve().is_relative_to(gateway.ROOT / "src"))
            self.assertIn(path.suffix, (".java", ".cpp", ".h", ".xml", ".py", ".json"))
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), pin)

    def test_source_change_rejected(self) -> None:
        original = gateway.digest

        def changed(path: Path) -> str:
            return "0" * 64 if path.name == "ControllerPoseGateway.java" else original(path)

        with patch.object(gateway, "digest", changed), self.assertRaisesRegex(ValueError, "ControllerPoseGateway"):
            gateway.source_hashes()

    def test_manifest(self) -> None:
        root = ElementTree.parse(gateway.HERE / "AndroidManifest.xml").getroot()
        attr = "{http://schemas.android.com/apk/res/android}"
        self.assertEqual(root.get("package"), "local.vrx.posegateway.v2")
        self.assertEqual(root.get(attr + "versionName"), "1.4.0-vrx-pose-gateway-ring-window")
        self.assertEqual(root.get(attr + "versionCode"), "32")
        self.assertEqual(root.find("application/service").get(attr + "name"), "local.vrx.bridge.ControllerPoseGateway")
        receiver = root.find("application/receiver")
        self.assertEqual(receiver.get(attr + "name"), "local.vrx.bridge.ControllerPoseBootReceiver")

    def test_output_confinement(self) -> None:
        for target in (gateway.ROOT / LANE, gateway.OUT / LANE, gateway.OUT / "source_build/test/wrong",
                       gateway.OUT / "source_build/test/../../test" / LANE):
            with self.subTest(target=target), self.assertRaises(ValueError):
                gateway._output(target)

    def test_byte_lock(self) -> None:
        self.assertEqual((gateway.SIZE, gateway.TARGET), (1213002, PIN))
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            gateway._verify(gateway.HERE / "AndroidManifest.xml", PIN)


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
        checks.assertEqual(apk.stat().st_size, 1213002)
        checks.assertLess(receipt.stat().st_size, 65536)
        row = json.loads(receipt.read_bytes())
        checks.assertEqual(row["status"], "exact_pose_gateway_v32_rebuilt")
        checks.assertEqual(row["sources"], sources)
        checks.assertEqual((row["artifact"], row["sha256"], row["bytes"]), (apk.name, PIN, 1213002))
        checks.assertEqual(gateway.digest(apk), PIN)
        checks.assertIs(row["signature_verified"], True)
        for key in ("readback_used_as_build_input", "historical_binary_used_as_build_input", "device_access"):
            checks.assertIs(row[key], False)
        with ZipFile(apk) as package:
            checks.assertIsNone(package.testzip())
            checks.assertEqual({n: package.getinfo(n).date_time for n in gateway.MEMBERS}, gateway.MEMBERS)
            members = {n: hashlib.sha256(package.read(n)).hexdigest() for n in gateway.MEMBERS}
            checks.assertEqual(members["classes.dex"], DEX)
            checks.assertEqual(row["members"], members)
        apks.append(apk)
        receipts.append(receipt)
    checks.assertFalse(apks[0].parent.samefile(apks[1].parent))
    checks.assertFalse(apks[0].samefile(apks[1]))
    checks.assertFalse(receipts[0].samefile(receipts[1]))
    checks.assertTrue(apks[0].read_bytes() == apks[1].read_bytes(), "Different signed APK bytes")
    print(json.dumps({"status": "verified", "sha256": PIN, "bytes": 1213002, "runs": [first, second]}))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--pair"]:
        if len(sys.argv) != 4:
            sys.exit("Expected --pair FIRST_TAG SECOND_TAG")
        verify_pair(sys.argv[2], sys.argv[3])
    else:
        unittest.main()
