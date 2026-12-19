"""Unit checks for the declarative SYSTEM_EXT VINTF source."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import sys
import unittest
from xml.etree import ElementTree


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_vintf  # noqa: E402


class SystemExtVintfTests(unittest.TestCase):
    def test_exact_identity(self) -> None:
        data = build_vintf.render()
        self.assertEqual(len(data), build_vintf.EXPECTED_SIZE)
        self.assertEqual(sha256(data).hexdigest(), build_vintf.EXPECTED_SHA256)

    def test_exact_provider_instances(self) -> None:
        root = ElementTree.fromstring(build_vintf.render())
        names = [element.text for element in root.iter("fqname")]
        self.assertEqual(names.count("@1.0::ICameraProvider/default"), 1)
        self.assertEqual(names.count("@1.0::IImu/default"), 1)
        self.assertEqual(names.count("@1.0::IControllerProvider/default"), 1)
        self.assertEqual(names.count("@1.0::IDeviceCert/default"), 1)
        self.assertEqual(names.count("@1.0::IIad/default"), 1)


if __name__ == "__main__":
    unittest.main()
