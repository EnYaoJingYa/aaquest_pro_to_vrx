"""V287 geometry math leaf; use synthetic host fixtures only.

Extracted from verified historical source, excluding all firmware, runtime,
device-specific and service operations. No I/O or device inputs.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import atan, degrees, isclose, isfinite
from struct import Struct

EyeTangents = tuple[float, float, float, float]
Sample = tuple[float, float, float, float, float, float, float, float]
LensSamples = dict[tuple[int, int], Sample]


MESH_MAGIC = 0x56347807
HEADER = Struct("<IIQQII4f4I8f")
VERTEX = Struct("<10f")


@dataclass(frozen=True)
class MeshDisplay:
    """Display parameters for the mesh's physical viewport and eye textures."""

    device_model: int
    headset_model: int
    panel_pixels: tuple[int, int]
    eye_texture_pixels: tuple[int, int]
    panel_meters: tuple[float, float]
    lens_separation_meters: float
    horizontal_offset_meters: float


def fov_degrees(bounds: EyeTangents) -> tuple[float, float, float, float]:
    """Return the Quest header's up, down, left, right magnitudes."""
    left, right, down, up = bounds
    return degrees(atan(up)), degrees(atan(-down)), degrees(atan(-left)), degrees(atan(right))


def encode_quest_mesh(
    eyes: tuple[LensSamples, LensSamples],
    fovs: tuple[EyeTangents, EyeTangents],
    display: MeshDisplay,
) -> bytes:
    """Pack the native header and two eye runs per row. Offsets belong to draw positions."""
    panel_width, panel_height = display.panel_pixels
    if panel_width < 2 or panel_width % 2 or panel_height < 1 or min(display.eye_texture_pixels) < 1:
        raise ValueError("Expected a side-by-side scanout and positive eye texture dimensions")
    positive_meters = display.lens_separation_meters, *display.panel_meters
    if not all(isfinite(value) and value > 0 for value in positive_meters):
        raise ValueError("Lens separation and panel dimensions must be positive and finite")
    if not isfinite(display.horizontal_offset_meters):
        raise ValueError("Horizontal offset must be finite")

    keys = eyes[0].keys()
    xs = sorted({x for x, _ in keys})
    ys = sorted({y for _, y in keys})
    columns, rows = len(xs) - 1, len(ys) - 1
    if (columns < 1 or rows < 1 or keys != eyes[1].keys()
            or len(keys) != len(xs) * len(ys)):
        raise ValueError("Both eyes must have the same complete grid")
    for fov in fovs:
        left, right, down, up = fov
        if not all(map(isfinite, fov)) or not (left < 0 < right and down < 0 < up):
            raise ValueError("Expected signed tangents bounding both axes")

    width_step = panel_width / (2 * columns)
    height_step = panel_height / rows
    payload = bytearray(HEADER.size + len(keys) * 2 * VERTEX.size)
    HEADER.pack_into(
        payload, 0, MESH_MAGIC, 0, display.device_model, display.headset_model, columns, rows,
        display.lens_separation_meters, display.horizontal_offset_meters, *display.panel_meters,
        *display.panel_pixels, *display.eye_texture_pixels, *fov_degrees(fovs[0]), *fov_degrees(fovs[1]),
    )
    position = HEADER.size
    for row, y in enumerate(ys):
        bottom, top = max(0, row - 1), min(rows, row + 1)
        dy = (top - bottom) * height_step
        for eye in eyes:
            for column, x in enumerate(xs):
                start, stop = max(0, column - 1), min(columns, column + 1)
                dx = (stop - start) * width_step
                clip_x, clip_y, *rgb = eye[x, y]
                if not (isclose(clip_x, 2 * column / columns - 1, abs_tol=1e-6)
                        and isclose(clip_y, 2 * row / rows - 1, abs_tol=1e-6)):
                    raise ValueError("Quest's loader reconstructs regular, untranslated clip positions")
                lower_x, upper_x = eye[xs[start], y], eye[xs[stop], y]
                lower_y, upper_y = eye[x, ys[bottom]], eye[x, ys[top]]
                green_dx = ((upper_x[4] - lower_x[4]) / dx, (upper_x[5] - lower_x[5]) / dx)
                green_dy = ((upper_y[4] - lower_y[4]) / dy, (upper_y[5] - lower_y[5]) / dy)
                if not all(map(isfinite, (*rgb, *green_dx, *green_dy))):
                    raise ValueError("Lens coordinates and their derivatives must be finite")
                VERTEX.pack_into(payload, position, *rgb, *green_dx, *green_dy)
                position += VERTEX.size
    return bytes(payload)
