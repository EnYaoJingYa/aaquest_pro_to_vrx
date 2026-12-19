"""Unit checks for the camera-service init source."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import sys
import unittest


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_camera_init_rc  # noqa: E402


class CameraInitRcTests(unittest.TestCase):
    def test_exact_identity(self) -> None:
        data = generate_camera_init_rc.render()
        self.assertEqual(len(data), generate_camera_init_rc.EXPECTED_SIZE)
        self.assertEqual(sha256(data).hexdigest(), generate_camera_init_rc.EXPECTED_SHA256)

    def test_has_no_duplicate_interface_line(self) -> None:
        text = generate_camera_init_rc.render().decode("ascii")
        self.assertNotIn("interface ", text)
        self.assertIn("class late_start\n    disabled\n", text)
        self.assertIn("property:sys.boot_completed=1", text)


if __name__ == "__main__":
    unittest.main()
