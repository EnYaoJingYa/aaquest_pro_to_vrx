"""Measure the first boot candidate against the VRX baseline."""

import argparse
from contextlib import ExitStack
import csv
from hashlib import sha256
import json
from math import ceil, floor, fsum, hypot, isfinite, radians, sqrt, tan
from pathlib import Path
import sys
from xml.etree import ElementTree
from zipfile import ZipFile

from stage_xr_inputs import HERE, SYSTEM, protobuf

sys.path.insert(0, str(HERE.parents[1] / "tools" / "python-ext4"))
from ext4 import Directory, File, Volume


LensSamples = dict[tuple[int, int], tuple[float, ...]]
EyeTangents = tuple[float, float, float, float]


def inode_at(volume, path):
    try:
        return volume.inode_at(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def list_dir(volume, path):
    inode = inode_at(volume, path)
    if not isinstance(inode, Directory):
        return []
    return sorted(entry.name_str for entry, _ in inode.opendir()
                  if entry.name_str not in (".", ".."))


def file_bytes(volume, path):
    node = inode_at(volume, path)
    if not isinstance(node, File):
        raise FileNotFoundError(path)
    with node.open("rb") as stream:
        return stream.read()


def normalize_vrx_lens_grid(
    data: bytes, path: str,
) -> tuple[dict[str, str], LensSamples]:
    """Decode the forward (reference to panel) pass of the method-zero CSV."""
    rows = csv.reader(data.decode("utf-8-sig").splitlines())
    metadata = {}
    for row in rows:
        if row[:2] == ["Index X", "Index Y"]:
            break
        if row and row[0]:
            metadata[row[0]] = row[1]
    else:
        raise ValueError(f"Missing sample header in {path}")
    if row[2:] != ["RefLoc X", "RefLoc Y", "R_Dist X", "R_Dist Y",
                    "G_Dist X", "G_Dist Y", "B_Dist X", "B_Dist Y"]:
        raise ValueError(f"Unexpected distortion columns in {path}")
    if metadata["Distortion Method"] != "0":
        raise ValueError(f"Unsupported distortion method in {path}")
    width = int(metadata["NumCols"])
    height = int(metadata["NumRows"])
    calibration_width = float(metadata["Width"])
    calibration_height = float(metadata["Height"])
    if not all(isfinite(size) and size > 0 for size in (calibration_width, calibration_height)):
        raise ValueError(f"Invalid calibration dimensions in {path}")
    samples = {}
    for row in rows:
        if not any(row):
            continue
        coordinates = tuple(map(float, row[2:]))
        if len(row) != 10 or not all(map(isfinite, coordinates)):
            raise ValueError(f"Malformed distortion sample in {path}")
        index = int(row[0]), int(row[1])
        if index in samples:
            raise ValueError(f"Duplicate distortion sample {index} in {path}")
        x, y, red_x, red_y, green_x, green_y, blue_x, blue_y = coordinates
        samples[index] = (
            2 * x / calibration_width, 2 * y / calibration_height,
            red_x / calibration_width + 0.5, red_y / calibration_height + 0.5,
            green_x / calibration_width + 0.5, green_y / calibration_height + 0.5,
            blue_x / calibration_width + 0.5, blue_y / calibration_height + 0.5,
        )
    if (width <= 0 or height <= 0 or len(samples) != width * height
            or len({x for x, _ in samples}) != width or len({y for _, y in samples}) != height):
        raise ValueError(f"Incomplete distortion grid in {path}")
    return metadata, samples


def vrx_panel_lookup(samples: LensSamples) -> LensSamples:
    """Invert the RGB triangles as in Lenovo 1154 CreateCustomMeshes(false).

    Each Quest vertex has a fixed panel position. Interpolate RefLoc on the
    triangle whose distorted RGB positions cover it. Outside the lens, continue
    the boundary UV radially beyond the eye texture to avoid smearing its edge.
    """
    xs = sorted({x for x, _ in samples})
    ys = sorted({y for _, y in samples})
    w, h = len(xs) - 1, len(ys) - 1
    if min(w, h) < 1 or len(samples) != (w + 1) * (h + 1):
        raise ValueError("Incomplete lens grid")
    panel = {}
    for j, y in enumerate(ys):
        for i, x in enumerate(xs):
            ref = samples[x, y]
            if (len(ref) != 8 or not all(map(isfinite, ref))
                    or abs(ref[0] - (2 * i / w - 1)) > 1e-6
                    or abs(ref[1] - (2 * j / h - 1)) > 1e-6):
                raise ValueError("Expected a regular method-zero reference grid")
            panel[i, j] = [2 * i / w - 1, 2 * j / h - 1]

    def cross(a, b):
        return a[0] * b[1] - a[1] * b[0]

    def delta(a, b):
        return a[0] - b[0], a[1] - b[1]

    perimeter = ([(i, 0) for i in range(w)] + [(w, j) for j in range(h)]
                 + [(i, h) for i in range(w, 0, -1)] + [(0, j) for j in range(h, 0, -1)])
    for channel in (2, 4, 6):
        points = {}
        for i, j in panel:
            row = samples[xs[i], ys[j]]
            points[i, j] = (row[channel] * w, row[channel + 1] * h)
        uv = {}
        for j in range(h):
            for i in range(w):
                a, c = (i, j), (i + 1, j + 1)
                for b, end in (((i + 1, j), c), (c, (i, j + 1))):
                    p, q, r = points[a], points[b], points[end]
                    u, v = delta(q, p), delta(r, p)
                    area = cross(u, v)
                    if area <= 1e-10:
                        raise ValueError("Folded or degenerate lens triangle")
                    x0, y0 = map(min, zip(p, q, r))
                    x1, y1 = map(max, zip(p, q, r))
                    for y in range(max(0, ceil(y0)), min(h, floor(y1)) + 1):
                        for x in range(max(0, ceil(x0)), min(w, floor(x1)) + 1):
                            t = delta((x, y), p)
                            s1, s2 = cross(t, v) / area, cross(u, t) / area
                            if min(s1, s2, 1 - s1 - s2) < -1e-9:
                                continue
                            uv[x, y] = tuple((a[k] + s1 * (b[k] - a[k]) + s2 * (end[k] - a[k]))
                                             / size for k, size in enumerate((w, h)))

        center = (w / 2, h / 2)
        edges = []
        for a, b in zip(perimeter, perimeter[1:] + perimeter[:1]):
            p, q = delta(points[a], center), delta(points[b], center)
            if cross(p, q) <= 0:
                raise ValueError("Invalid lens boundary")
            edges.append((p, q, a, b))
        for key, result in panel.items():
            if key in uv:
                result.extend(uv[key])
                continue
            ray = delta(key, center)
            for p, q, a, b in edges:
                sa, sb = cross(ray, q), cross(p, ray)
                if min(sa, sb) < -1e-9:
                    continue
                area = cross(p, q)
                if sa + sb < area - 1e-8:
                    raise ValueError("Hole inside lens coverage")
                result.extend(0.5 + (sa * (a[k] / size - 0.5) + sb * (b[k] / size - 0.5)) / area
                              for k, size in enumerate((w, h)))
                break
            else:
                raise ValueError("Missing boundary segment")
    return {(xs[i], ys[j]): tuple(row) for (i, j), row in panel.items()}


def vrx_render_tangents(config: dict, eye: str) -> EyeTangents:
    """Read signed (left, right, down, up) bounds using Lenovo's render FOV rules."""
    if eye not in ("left", "right"):
        raise ValueError(f"Unexpected eye {eye}")
    if "renderFov" in config:
        override = config["renderFov"]
        left = float(override["fovLeft"])
        right = float(override["fovRight"])
        if eye == "left":
            left, right = -right, -left
        down, up = float(override["fovDown"]), float(override["fovUp"])
        angles = left, right, down, up
        if not all(-90 < angle < 90 for angle in angles):
            raise ValueError(f"Invalid {eye} render FOV override")
        tangents = tan(radians(left)), tan(radians(right)), tan(radians(down)), tan(radians(up))
    else:
        near, _, left, right, up, down = config["frustum"][f"{eye}Frustum"]
        if not isfinite(near) or near <= 0:
            raise ValueError(f"Invalid {eye} near plane")
        tangents = -abs(left) / near, abs(right) / near, -abs(down) / near, abs(up) / near
    left, right, down, up = tangents
    if not all(map(isfinite, tangents)) or not (left < 0 < right and down < 0 < up):
        raise ValueError(f"Invalid {eye} render FOV bounds")
    return tangents


def unproject_vrx_lens_samples(
    samples: LensSamples, tangents: EyeTangents, mesh_offset: tuple[float, float] = (0.0, 0.0),
) -> LensSamples:
    """Translate clip vertices and unproject their RGB UVs to (tan_x, tan_y, -1)."""
    left, right, down, up = tangents
    width = right - left
    height = up - down
    offset_x, offset_y = mesh_offset
    if not isfinite(offset_x) or not isfinite(offset_y):
        raise ValueError("Mesh offset must be finite")
    return {
        index: (x + offset_x, y + offset_y, left + width * ru, down + height * rv,
                left + width * gu, down + height * gv, left + width * bu, down + height * bv)
        for index, (x, y, ru, rv, gu, gv, bu, bv) in samples.items()
    }


def vrx_rgb_scale_fit(samples: LensSamples) -> dict[str, dict[str, float]]:
    """Fit the red and blue sampling UVs to a centered scale of green UVs."""
    green_energy = fsum(
        (sample[axis] - 0.5) ** 2 for sample in samples.values() for axis in (4, 5)
    )
    if not green_energy:
        raise ValueError("Cannot fit a scale to a constant green distortion grid")

    fits = {}
    for channel, start in (("red", 2), ("blue", 6)):
        scale = fsum(
            (sample[4 + axis] - 0.5) * (sample[start + axis] - 0.5)
            for sample in samples.values() for axis in (0, 1)
        ) / green_energy
        residuals = [hypot(
            sample[start] - (0.5 + scale * (sample[4] - 0.5)),
            sample[start + 1] - (0.5 + scale * (sample[5] - 0.5)),
        ) for sample in samples.values()]
        fits[channel] = {
            "sample_uv_scale_relative_to_green": scale,
            "rms_uv_residual": sqrt(fsum(error ** 2 for error in residuals) / len(residuals)),
            "maximum_uv_residual": max(residuals),
        }
    return fits


def vrx_lens_grid(
    volume: Volume, path: str, tangents: EyeTangents, mesh_offset: tuple[float, float],
) -> dict[str, object]:
    """Verify the lens data and report its RGB spread in both coordinate systems."""
    data = file_bytes(volume, path)
    metadata, samples = normalize_vrx_lens_grid(data, path)
    rays = unproject_vrx_lens_samples(vrx_panel_lookup(samples), tangents, mesh_offset)
    max_rgb_spread = max(
        max(sample[axis::2]) - min(sample[axis::2])
        for sample in samples.values() for axis in (2, 3)
    )
    max_rgb_tangent_spread = max(
        max(sample[axis::2]) - min(sample[axis::2])
        for sample in rays.values() for axis in (2, 3)
    )
    return {"path": path, "sha256": sha256(data).hexdigest(),
            "version": metadata["Version"],
            "grid_size": [int(metadata["NumCols"]), int(metadata["NumRows"])],
            "max_rgb_uv_spread": max_rgb_spread,
            "centered_rgb_sample_uv_fit": vrx_rgb_scale_fit(samples),
            "render_tangents_left_right_down_up": tangents,
            "translated_clip_bounds": [[min(ray[axis] for ray in rays.values()),
                                        max(ray[axis] for ray in rays.values())]
                                       for axis in (0, 1)],
            "max_rgb_tangent_spread": max_rgb_tangent_spread}


def vrx_optics_evidence(image: Path, physical_mode: list[int] | None) -> dict[str, object]:
    """Record saved calibration independently of the observed scanout mode."""
    config_path = "/slam/xr_device_config.json"
    with image.open("rb") as stream:
        volume = Volume(stream)
        config_data = file_bytes(volume, config_path)
        config = json.loads(config_data)
        display = config["display"]
        lens = {eye: vrx_lens_grid(volume, f"/slam/svrapi_lens_{eye}.csv",
                                  vrx_render_tangents(config, eye),
                                  tuple(display[f"meshOffset{eye.capitalize()}"]))
                for eye in ("left", "right")}
    saved_mode = [*display["resolution"], display["displayRefreshRate"]]
    return {
        "persist_image": str(image),
        "saved_calibration": {
            "path": config_path,
            "sha256": sha256(config_data).hexdigest(),
            "device": config["device"],
            "configured_mode": saved_mode,
            "cac_mode": display["cacMode"],
            "mesh_offsets": [display["meshOffsetLeft"], display["meshOffsetRight"]],
        },
        "lens_grids": lens,
        "observed_physical_mode": physical_mode,
        "saved_mode_matches_observed": saved_mode == physical_mode if physical_mode else None,
    }


def vndk_packages(volumes):
    result = {}
    for partition, volume in volumes.items():
        root = "/system" if partition == "system" else ""
        for name in list_dir(volume, root + "/apex"):
            if not name.startswith("com.android.vndk."):
                continue
            path = root + "/apex/" + name
            node = volume.inode_at(path)
            if isinstance(node, Directory):
                data = file_bytes(volume, path + "/apex_manifest.pb")
            else:
                with node.open("rb") as stream, ZipFile(stream) as package:
                    data = package.read("apex_manifest.pb")
            key = protobuf(data)[1][0].decode("ascii")
            result[key] = {"partition": partition, "path": path,
                           "flattened": isinstance(node, Directory)}
    return result


def document(volume, path):
    return ElementTree.fromstring(file_bytes(volume, path))


def display_requirements(volume):
    root = document(volume, "/system/etc/vintf/compatibility_matrix.device.xml")
    return {
        hal.findtext("name"): [tag.text for tag in hal.findall("version")]
        for hal in root.findall("hal")
        if hal.get("optional") == "false" and "display" in hal.findtext("name", "")
    }


def display_manifests(volumes):
    result = {}
    for volume in volumes.values():
        base = "/etc/vintf/"
        paths = [base + "manifest.xml"]
        paths += [base + "manifest/" + n for n in list_dir(volume, base + "manifest")]
        for path in paths:
            if not path.endswith(".xml") or not isinstance(inode_at(volume, path), File):
                continue
            for hal in document(volume, path).findall("hal"):
                name = hal.findtext("name", "")
                if not any(key in name for key in ("display", "graphics.composer")):
                    continue
                versions = {tag.text for tag in hal.findall("version")}
                versions.update(tag.text[1:].split("::", 1)[0]
                                for tag in hal.findall("fqname") if tag.text.startswith("@"))
                result.setdefault(name, set()).update(versions)
    return {name: sorted(values) for name, values in sorted(result.items())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("--vrx-persist", type=Path, help="Audit the saved Lenovo optics from persist.img")
    parser.add_argument("--physical-mode", type=int, nargs=3, metavar=("WIDTH", "HEIGHT", "HZ"),
                        help="Physical mode observed independently on the target")
    args = parser.parse_args()
    inputs = args.inputs.resolve()
    if not inputs.is_relative_to(HERE):
        parser.error("Inputs must be under the ROM project directory")
    if args.vrx_persist:
        evidence = vrx_optics_evidence(args.vrx_persist.resolve(), args.physical_mode)
        print(json.dumps(evidence, indent=2))
        return
    if args.physical_mode:
        parser.error("--physical-mode requires --vrx-persist")
    records = json.loads((inputs / "inputs.json").read_text(encoding="utf-8"))
    with ExitStack() as stack:
        volumes = {
            source: {
                name: Volume(stack.enter_context((inputs / item["image"]).open("rb")))
                for name, item in records[source].items()
            } for source in ("quest", "vrx")
        }
        quest = volumes["quest"]
        vrx = volumes["vrx"]
        quest_vndk = vndk_packages({p: quest[p] for p in SYSTEM})
        vrx_vndk = vndk_packages({p: vrx[p] for p in SYSTEM})
        required = display_requirements(quest["system"])
        declared = display_manifests({p: vrx[p] for p in ("vendor", "odm")})
        suffix = "ab"[records["slot_metadata"]]
        layout = records["layout"]
        sizes = {}
        for name in SYSTEM:
            current = layout["partitions"][f"{name}_{suffix}"]["bytes"]
            candidate = records["quest"][name]["bytes"]
            sizes[name] = {"vrx_bytes": current, "quest_bytes": candidate,
                           "extra_bytes_required": max(0, candidate - current)}
        free = (layout["bytes"] - layout["first_sector"] * 512 -
                sum(length for part in layout["partitions"].values()
                    for offset, length in part["extents"] if offset is not None))
        apex = inputs / "gsi_vndk_v30.apex"
        reserve_vndk = (apex.stat().st_size if apex.is_file() else 128 * 1024**2) + 16 * 1024**2
        system_spare = sizes["system"]["vrx_bytes"] - sizes["system"]["quest_bytes"] - reserve_vndk
        product_growth = sizes["product"]["extra_bytes_required"]
        blocking = []
        if "com.android.vndk.v30" not in quest_vndk:
            blocking.append("Quest framework image lacks VNDK 30 used by VRX vendor")
        for name in ("product", "system_ext", "system"):
            extra = sizes[name]["extra_bytes_required"]
            if extra:
                blocking.append(f"{name} exceeds its current logical partition by {extra} bytes")
        for name, versions in required.items():
            if not set(versions).intersection(declared.get(name, [])):
                blocking.append(f"Donor display contract {name} {versions} is not declared by VRX")
        if "com.meta.xr.apex" in list_dir(quest["odm"], "/apex"):
            blocking.append("Meta XR runtime is in donor odm, which is not in the boot mix")
        report = {
            "status": "blocked" if blocking else "requires_vintf_and_boot_validation",
            "first_boot_blockers": blocking,
            "quest_vndk": quest_vndk, "vrx_vndk": vrx_vndk,
            "quest_required_display_hal": required, "vrx_display_declarations": declared,
            "logical_partition_sizes": sizes,
            "cow_entries": [name for name in layout["partitions"] if name.endswith("-cow")],
            "layout_budget": {
                "currently_free_bytes": free,
                "reserved_in_system_for_vndk_bytes": reserve_vndk,
                "system_capacity_after_releasing_product_growth":
                    sizes["system"]["vrx_bytes"] - product_growth,
                "releasing_product_growth_from_system_fits_by_size":
                    system_spare >= product_growth,
                "status": "capacity_math_only",
            },
        }
    path = inputs / "boot_audit.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(path)
    for blocker in blocking:
        print(f"- {blocker}")


if __name__ == "__main__":
    main()
