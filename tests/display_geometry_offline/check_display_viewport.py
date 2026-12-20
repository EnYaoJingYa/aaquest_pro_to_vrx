"""Offline TimeWarp geometry and synthetic stereo marker acceptance checks."""
from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
import re
import sys
from typing import Any

PROJECT = Path(__file__).resolve().parents[2]
PANEL_WIDTH, PANEL_HEIGHT = 4560, 2280
EXPECTED_DONOR = 3600
VIEWPORT_KEY = b"ro.ovr.timewarpViewportWidth"
STOCK_SHA = "4752ae78d0cf103ad5a2849b26209879cefec362f22d663878832af079fc28da"
CANDIDATE_SHA = "a78810cde5ec4a32808c2fb3ffb13f4f62b6be247ecd08fd7eb5a6b4ed0c9217"
IMAGE_BYTES = 339931136


@dataclass(frozen=True)
class Marker:
    """Synthetic panel-index marker; no sensor reading or calibration value."""

    eye: str
    anchor: str
    frame: int
    x: int
    y: int


def viewport_width(properties: bytes) -> int:
    """Parse exactly one canonical viewport integer, never expose other fields."""
    # Count all assignments, including malformed duplicate assignments.
    pattern = rb"^\s*" + re.escape(VIEWPORT_KEY) + rb"\s*=\s*(.*?)\s*$"
    values = [match.group(1) for line in properties.splitlines() if (match := re.fullmatch(pattern, line))]
    if len(values) != 1 or not re.fullmatch(rb"[1-9][0-9]{0,5}", values[0]):
        raise ValueError("Expected one valid viewport width assignment")
    return int(values[0])


def panel_xy(x: int, y: int, orientation: int) -> tuple[int, int]:
    """Project a logical panel pixel index to a named synthetic orientation."""
    if orientation == 0:
        return x, y
    if orientation == 90:
        return PANEL_HEIGHT - 1 - y, x
    if orientation == 180:
        return PANEL_WIDTH - 1 - x, PANEL_HEIGHT - 1 - y
    if orientation == 270:
        return y, PANEL_WIDTH - 1 - x
    raise ValueError("Unsupported synthetic rotation")


def anchors(viewport: int, orientation: int = 0) -> dict[tuple[str, str], tuple[int, int]]:
    """Compute asymmetric anchors for both eyes including both seam edges."""
    if type(viewport) is not int or viewport != PANEL_WIDTH or viewport != 2 * PANEL_HEIGHT:
        raise ValueError("Viewport does not cover two complete panel eye regions")
    # Deliberately asymmetric points so swapping axes or eye regions cannot pass.
    local = {
        "top": (23, 7), "bottom": (101, PANEL_HEIGHT - 1),
        "left": (0, 61), "right": (PANEL_HEIGHT - 1, 113),
    }
    return {(eye, name): panel_xy(offset + x, y, orientation)
            for eye, offset in (("left", 0), ("right", PANEL_HEIGHT)) for name, (x, y) in local.items()}


def validate_markers(markers: list[Marker], viewport: int, orientation: int = 0) -> dict[str, Any]:
    """Require all independent marker rows to match one same-frame geometry."""
    expected = anchors(viewport, orientation)
    frames = {item.frame for item in markers}
    if any(type(item.frame) is not int or item.frame < 0 for item in markers) or len(frames) != 1:
        raise ValueError("Markers do not belong to one valid frame")
    observed: dict[tuple[str, str], tuple[int, int]] = {}
    for item in markers:
        key = item.eye, item.anchor
        if key in observed or key not in expected:
            raise ValueError("Duplicate or unknown eye/anchor marker")
        if type(item.x) is not int or type(item.y) is not int:
            raise ValueError("Marker coordinates must be integer pixel indices")
        observed[key] = item.x, item.y
    if observed.keys() != expected.keys():
        raise ValueError("Missing eye anchor")
    if any(observed[key] != coordinates for key, coordinates in expected.items()):
        raise ValueError("Eye order, viewport edge or orientation does not match")
    return {"synthetic_markers": len(observed), "orientation_degrees_for_fixture": orientation,
            "physical_panel_verified": False, "live_headset_verified": False}


def golden_markers() -> list[Marker]:
    """Literal independent marker fixture; never derived with `anchors`."""
    return [Marker("left", "top", 4, 23, 7), Marker("left", "bottom", 4, 101, 2279),
            Marker("left", "left", 4, 0, 61), Marker("left", "right", 4, 2279, 113),
            Marker("right", "top", 4, 2303, 7), Marker("right", "bottom", 4, 2381, 2279),
            Marker("right", "left", 4, 2280, 61), Marker("right", "right", 4, 4559, 113)]


def sha256_stream(stream: Any) -> str:
    """Compute the input digest without writing or extracting a file."""
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def read_pinned_width(path: Path, expected_sha: str) -> int:
    """Read the geometry property from a pinned donor or reviewed build only."""
    from ext4 import Volume
    from ext4.inode import File
    if not path.is_file() or path.is_symlink() or path.stat().st_size != IMAGE_BYTES:
        raise ValueError("Expected one pinned ordinary PRODUCT image")
    with path.open("rb") as stream:
        if sha256_stream(stream) != expected_sha:
            raise ValueError("Input digest mismatch")
        stream.seek(0)
        inode = Volume(stream).inode_at("/etc/build.prop")
        if not isinstance(inode, File) or inode.i_size > 64 * 1024:
            raise ValueError("Unexpected geometry-property location")
        return viewport_width(inode.open().read())


def image_comparison() -> dict[str, Any]:
    """Tie the model to two existing clean build outputs, not to the old ROM."""
    sys.path.insert(0, str(PROJECT / "toolchain/local/python-ext4"))
    donor = PROJECT / "inputs/quest_pro_v74/partitions/quest_product.img"
    original_width = read_pinned_width(donor, STOCK_SHA)
    if original_width != EXPECTED_DONOR:
        raise ValueError("Unexpected original fixture width")
    results = {}
    for run in ("run-20261218-driver1", "run-20261218-driver2"):
        image = PROJECT / "out/independent_build" / run / "product/project/out/product/driver/product.candidate.img"
        width = read_pinned_width(image, CANDIDATE_SHA)
        results[run] = {"candidate_property_width": width, **validate_markers(golden_markers(), width)}
    return {"donor_property_width": original_width, "pinned_candidate_sha256": CANDIDATE_SHA,
            "existing_clean_candidate_runs": results}


def main() -> int:
    """Run the host fixture, optionally checking pinned build artifacts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--existing-product-builds", action="store_true")
    arguments = parser.parse_args()
    fixtures = golden_markers()
    result: dict[str, Any] = {"scope": "offline_synthetic_stereo_viewport", "device_io": False,
                              "synthetic_balanced_panel": validate_markers(fixtures, PANEL_WIDTH)}
    defects = {
        "old_3600_viewport": (fixtures, EXPECTED_DONOR),
        "eye_swap": ([replace(item, eye="right" if item.eye == "left" else "left") for item in fixtures], PANEL_WIDTH),
        "one_pixel_seam_gap": ([replace(item, x=item.x + 1) if item.eye == "right" and item.anchor == "left"
                                else item for item in fixtures], PANEL_WIDTH),
        "vertical_flip": ([replace(item, y=PANEL_HEIGHT - 1 - item.y) for item in fixtures], PANEL_WIDTH),
        "mixed_frames": ([replace(fixtures[0], frame=999), *fixtures[1:]], PANEL_WIDTH),
    }
    rejected = {}
    for name, (markers, width) in defects.items():
        try:
            validate_markers(markers, width)
        except ValueError as exc:
            rejected[name] = str(exc)
        else:
            raise RuntimeError(f"Negative control accepted: {name}")
    result["rejected_synthetic_defects"] = rejected
    if arguments.existing_product_builds:
        result["pinned_image_property_comparison"] = image_comparison()
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())