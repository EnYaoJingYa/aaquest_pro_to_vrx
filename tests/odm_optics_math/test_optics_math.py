"""Host regression using geometric placeholders only; never reads or saves a mesh."""
from dataclasses import replace
from math import radians, tan
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from optics_math import HEADER, MESH_MAGIC, VERTEX, MeshDisplay, encode_quest_mesh, fov_degrees


def synthetic_grid(offset: float = 0.0) -> dict:
    """Return a tiny, rectangular geometry fixture with visible per-eye differences."""
    return {
        (x, y): (
            float(2 * x - 1),
            float(2 * y - 1),
            0.125 + 0.50 * x + offset,
            0.125 + 0.50 * y,
            0.125 + 0.50 * x + 0.25 * y + offset,
            0.375 + 0.25 * x + 0.50 * y,
            0.125 + 0.50 * x + offset,
            0.125 + 0.50 * y,
        )
        for y in (0, 1)
        for x in (0, 1)
    }


DISPLAY = MeshDisplay(1, 2, (800, 400), (400, 400), (0.20, 0.10), 0.06, 0.0)
LENS_ANGLES = (-tan(radians(15)), tan(radians(30)), -tan(radians(45)), tan(radians(60)))
FOVS = (LENS_ANGLES, LENS_ANGLES)


class TestOpticsMath(unittest.TestCase):
    """Assert the recovered source's math, format and defensive input checks."""

    def test_asymmetric_angle_order(self) -> None:
        """The API order is up, down, left, right, all positive magnitudes."""
        actual = fov_degrees(LENS_ANGLES)
        for value, expected in zip(actual, (60, 45, 15, 30)):
            self.assertAlmostEqual(value, expected, places=7)

    def test_synthetic_order_and_derivatives(self) -> None:
        """Both eyes are serialized per row, with tracked per-pixel differences."""
        data = encode_quest_mesh((synthetic_grid(), synthetic_grid(0.1)), FOVS, DISPLAY)
        self.assertEqual(len(data), 416)
        decoded = HEADER.unpack_from(data)
        self.assertEqual(decoded[:6], (MESH_MAGIC, 0, 1, 2, 1, 1))
        self.assertEqual(decoded[10:14], (800, 400, 400, 400))
        left_top = VERTEX.unpack_from(data, HEADER.size)
        right_top = VERTEX.unpack_from(data, HEADER.size + 2 * VERTEX.size)
        for val, expected in zip(left_top[:6], (0.125, 0.125, 0.125, 0.375, 0.125, 0.125)):
            self.assertAlmostEqual(val, expected, places=7)
        self.assertAlmostEqual(right_top[0] - left_top[0], 0.1, places=7)
        for val, expected in zip(left_top[6:], (0.00125, 0.000625, 0.000625, 0.00125)):
            self.assertAlmostEqual(val, expected, places=7)
        self.assertEqual(
            data,
            encode_quest_mesh((dict(reversed(synthetic_grid().items())), synthetic_grid(0.1)), FOVS, DISPLAY),
        )

    def test_incomplete_grid_is_rejected(self) -> None:
        """A missing sample never yields a partial result."""
        grid = synthetic_grid()
        del grid[1, 1]
        with self.assertRaisesRegex(ValueError, "same complete grid"):
            encode_quest_mesh((grid, synthetic_grid()), FOVS, DISPLAY)

    def test_nonfinite_samples_and_bad_layout_are_rejected(self) -> None:
        """Malformed geometry fails without any device or renderer interaction."""
        grid = synthetic_grid()
        point = grid[0, 0]
        grid[0, 0] = (*point[:-1], float("nan"))
        with self.assertRaisesRegex(ValueError, "coordinates.*finite"):
            encode_quest_mesh((grid, synthetic_grid()), FOVS, DISPLAY)
        with self.assertRaisesRegex(ValueError, "side-by-side scanout"):
            encode_quest_mesh((synthetic_grid(), synthetic_grid()), FOVS, replace(DISPLAY, panel_pixels=(799, 400)))

    def test_bad_clip_position_and_fov_are_rejected(self) -> None:
        """A shifted clip grid and unsigned left tangent violate the contract."""
        grid = synthetic_grid()
        point = grid[0, 0]
        grid[0, 0] = (point[0] + 0.25, *point[1:])
        with self.assertRaisesRegex(ValueError, "regular, untranslated clip positions"):
            encode_quest_mesh((grid, synthetic_grid()), FOVS, DISPLAY)
        bad_fovs = ((0.0, *LENS_ANGLES[1:]), LENS_ANGLES)
        with self.assertRaisesRegex(ValueError, "signed tangents"):
            encode_quest_mesh((synthetic_grid(), synthetic_grid()), bad_fovs, DISPLAY)


if __name__ == "__main__":
    unittest.main(verbosity=2)
