"""Unit checks for the deterministic camera-profile source."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import sys
import unittest


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_camera_profile  # noqa: E402


class CameraProfileTests(unittest.TestCase):
    def test_exact_identity(self) -> None:
        data = generate_camera_profile.render()
        self.assertEqual(len(data), generate_camera_profile.EXPECTED_SIZE)
        self.assertEqual(sha256(data).hexdigest(), generate_camera_profile.EXPECTED_SHA256)

    def test_protocol_shape(self) -> None:
        text = generate_camera_profile.render().decode("ascii")
        self.assertTrue(text.startswith("vrx1154-v74-camera 9\n"))
        self.assertIn('"FromFile" "1154"', text)
        self.assertIn("trackingA \"\" 2\n", text)
        self.assertTrue(text.endswith("ctrl-trackingB \"\" 1\n"))


if __name__ == "__main__":
    unittest.main()
