"""Negative controls for an offline stereo metadata contract."""
from dataclasses import replace
import unittest

from check_display_viewport import Marker, PANEL_WIDTH, golden_markers, panel_xy, validate_markers, viewport_width


class StereoContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = golden_markers()

    def test_known_good(self) -> None:
        result = validate_markers(self.fixture, PANEL_WIDTH)
        self.assertEqual(result["synthetic_markers"], 8)
        self.assertFalse(result["physical_panel_verified"])
        self.assertFalse(result["live_headset_verified"])

    def test_swapped_eyes(self) -> None:
        invalid = [replace(item, eye="right" if item.eye == "left" else "left") for item in self.fixture]
        with self.assertRaisesRegex(ValueError, "Eye order"):
            validate_markers(invalid, PANEL_WIDTH)

    def test_vertical_and_horizontal_mirroring(self) -> None:
        for axis, bound in (("x", 4560), ("y", 2280)):
            with self.subTest(axis=axis), self.assertRaisesRegex(ValueError, "orientation"):
                mirrored = [replace(item, **{axis: bound - 1 - getattr(item, axis)}) for item in self.fixture]
                validate_markers(mirrored, PANEL_WIDTH)

    def test_left_seam_gap_and_right_overlap(self) -> None:
        for delta in (-1, 1):
            with self.subTest(delta=delta), self.assertRaisesRegex(ValueError, "viewport edge"):
                invalid = [replace(item, x=item.x + delta) if item.eye == "right" and item.anchor == "left"
                           else item for item in self.fixture]
                validate_markers(invalid, PANEL_WIDTH)

    def test_incomplete_eye_and_duplicate_anchor(self) -> None:
        with self.assertRaisesRegex(ValueError, "Missing"):
            validate_markers(self.fixture[:4], PANEL_WIDTH)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            validate_markers([*self.fixture, self.fixture[0]], PANEL_WIDTH)

    def test_unknown_eye(self) -> None:
        with self.assertRaisesRegex(ValueError, "unknown"):
            validate_markers([replace(self.fixture[0], eye="both"), *self.fixture[1:]], PANEL_WIDTH)

    def test_frame_mismatch_per_eye(self) -> None:
        invalid = [replace(item, frame=5) if item.eye == "right" else item for item in self.fixture]
        with self.assertRaisesRegex(ValueError, "one valid frame"):
            validate_markers(invalid, PANEL_WIDTH)

    def test_negative_and_boolean_frame_ids(self) -> None:
        for frame in (-1, True):
            with self.subTest(frame=frame), self.assertRaisesRegex(ValueError, "one valid frame"):
                validate_markers([replace(item, frame=frame) for item in self.fixture], PANEL_WIDTH)

    def test_legacy_and_partial_widths(self) -> None:
        for width in (3600, 4559, 4561, 4560.0):
            with self.subTest(width=width), self.assertRaisesRegex(ValueError, "two complete"):
                validate_markers(self.fixture, width)

    def test_fractional_or_boolean_position(self) -> None:
        for value in (23.0, False):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "integer pixel"):
                validate_markers([replace(self.fixture[0], x=value), *self.fixture[1:]], PANEL_WIDTH)

    def test_rotation_orthogonal_corner_mapping(self) -> None:
        for angle, first, last in ((0, (0, 0), (4559, 2279)), (90, (2279, 0), (0, 4559)),
                                   (180, (4559, 2279), (0, 0)), (270, (0, 4559), (2279, 0))):
            with self.subTest(angle=angle):
                self.assertEqual(panel_xy(0, 0, angle), first)
                self.assertEqual(panel_xy(4559, 2279, angle), last)

    def test_known_rotated_fixture(self) -> None:
        rotated = [Marker("left", "top", 4, 2272, 23), Marker("left", "bottom", 4, 0, 101),
                   Marker("left", "left", 4, 2218, 0), Marker("left", "right", 4, 2166, 2279),
                   Marker("right", "top", 4, 2272, 2303), Marker("right", "bottom", 4, 0, 2381),
                   Marker("right", "left", 4, 2218, 2280), Marker("right", "right", 4, 2166, 4559)]
        self.assertEqual(validate_markers(rotated, PANEL_WIDTH, 90)["synthetic_markers"], 8)
        with self.assertRaisesRegex(ValueError, "orientation"):
            validate_markers(rotated, PANEL_WIDTH, 270)
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            validate_markers(rotated, PANEL_WIDTH, 45)


class GeometryPropertyTests(unittest.TestCase):
    def test_one_crlf_assignment(self) -> None:
        self.assertEqual(viewport_width(b"# ro.ovr.timewarpViewportWidth=1\r\nro.ovr.timewarpViewportWidth=4560\r\n"), 4560)

    def test_duplicate_malformed_and_missing(self) -> None:
        for content in (b"", b"ro.ovr.timewarpViewportWidth=4560\nro.ovr.timewarpViewportWidth=broken\n",
                        b"ro.ovr.timewarpViewportWidth=04560\n", b"ro.ovr.timewarpViewportWidth=-1\n",
                        b"ro.ovr.timewarpViewportWidth=4560\nro.ovr.timewarpViewportWidth=3600\n"):
            with self.subTest(content=content), self.assertRaisesRegex(ValueError, "one valid"):
                viewport_width(content)


if __name__ == "__main__":
    unittest.main()