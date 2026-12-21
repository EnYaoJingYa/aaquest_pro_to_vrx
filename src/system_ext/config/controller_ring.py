"""Register Quest v74 skinned ring models to S1154 LEDs in the local grip frame."""
from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass

from vrx_controller_geometry import controller_frames


def require(ok, message):
    if not ok:
        raise ValueError("Controller model: " + message)


def add(a, b):
    return tuple(x + y for x, y in zip(a, b, strict=True))


def sub(a, b):
    return tuple(x - y for x, y in zip(a, b, strict=True))


def mul(a, k):
    return tuple(x * k for x in a)


def dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def unit(a):
    length = math.hypot(*a)
    require(math.isfinite(length) and length > 1e-10, "invalid direction")
    return mul(a, 1 / length)


def cross(a, b):
    x, y, z = a
    i, j, k = b
    return y*k - z*j, z*i - x*k, x*j - y*i


def compose(q, p):
    v = add(add(mul(p[:3], q[3]), mul(q[:3], p[3])), cross(q[:3], p[:3]))
    return unit((*v, q[3] * p[3] - dot(q[:3], p[:3])))


def rotate(q, p):
    v = mul(cross(q[:3], p), 2)
    return add(p, add(mul(v, q[3]), cross(q[:3], v)))


def unpack(raw):
    magic, version, size, n, kind = struct.unpack_from("<4sIII4s", raw)
    require((magic, version, size, kind) == (b"glTF", 2, len(raw), b"JSON")
            and n % 4 == 0 and n + 28 <= size, "invalid GLB")
    length, kind = struct.unpack_from("<I4s", raw, 20 + n)
    require(kind == b"BIN\0" and length + n + 28 == size, "missing embedded data")
    return json.loads(raw[20:20+n]), raw[28+n:]


def pack(doc, buf):
    data = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode()
    data += b" " * (-len(data) % 4)
    return (struct.pack("<4sIII4s", b"glTF", 2, 28 + len(data) + len(buf), len(data), b"JSON")
            + data + struct.pack("<I4s", len(buf), b"BIN\0") + buf)


def accessor(doc, buf, index, kind):
    acc = doc["accessors"][index]
    view = doc["bufferViews"][acc["bufferView"]]
    require(acc["type"] == kind and not acc.get("normalized") and "sparse" not in acc
            and view["buffer"] == 0, "unsupported accessor")
    fmt = struct.Struct("<" + {"MAT4": "16", "VEC3": "3", "VEC4": "4"}[kind]
                        + {5126: "f", 5121: "B", 5123: "H"}[acc["componentType"]])
    offset = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
    step = view.get("byteStride", fmt.size)
    end = offset + (acc["count"] - 1) * step + fmt.size
    require(0 < acc["count"] and step >= fmt.size and
            end <= view.get("byteOffset", 0) + view["byteLength"] <= len(buf), "invalid accessor range")
    return [fmt.unpack_from(buf, offset + i * step) for i in range(acc["count"])]


def body(doc, buf):
    """Apply the world joint and column-major inverse bind, ignoring animated buttons."""
    nodes = doc["nodes"]
    (root,) = doc["scenes"][doc.get("scene", 0)]["nodes"]
    (grip,) = nodes[root]["children"]
    require(nodes[grip]["name"] == "grip" and
            not {"translation", "scale", "rotation", "matrix"}.intersection(nodes[root]), "unexpected parent")
    (mesh,) = [n for n in nodes if "mesh" in n and "battery" not in n["name"].lower()]
    skin = doc["skins"][mesh["skin"]]
    (primitive,) = doc["meshes"][mesh["mesh"]]["primitives"]
    attrs = primitive["attributes"]
    positions = accessor(doc, buf, attrs["POSITION"], "VEC3")
    joints = accessor(doc, buf, attrs["JOINTS_0"], "VEC4")
    weights = accessor(doc, buf, attrs["WEIGHTS_0"], "VEC4")
    inv = accessor(doc, buf, skin["inverseBindMatrices"], "MAT4")[0]
    parents = {child: i for i, node in enumerate(nodes) for child in node.get("children", [])}
    joint = skin["joints"][0]
    q, t = (0, 0, 0, 1), (0, 0, 0)
    while True:
        node = nodes[joint]
        require("matrix" not in node and "scale" not in node, "expected a rigid bind chain")
        rot = unit(node.get("rotation", (0, 0, 0, 1)))
        t = add(rotate(rot, t), node.get("translation", (0, 0, 0)))
        q = compose(rot, q)
        if joint == grip:
            break
        joint = parents[joint]
    points = []
    for p, j, w in zip(positions, joints, weights, strict=True):
        if j[0] == 0 and w[0] >= 0.99999:
            v = tuple(dot(inv[i::4], (*p, 1)) for i in range(3))
            points.append(add(rotate(q, v), t))
    require(len(points) > 100 and all(math.isfinite(math.hypot(*p)) for p in points), "invalid body vertices")
    return nodes[grip], points


@dataclass(frozen=True)
class Ring:
    normal: tuple
    center: tuple
    radius: float


def fit(points, *, leds=False):
    """Find the support plane under the grip origin, then fit its rim in metres."""
    # Maximise the intercept of z = a*x+b*y+c subject to every point lying
    # above the plane. Search slopes, never absolute hand positions or angles.
    a = b = 0.
    for step in (0.2, 0.08, 0.03, 0.01, 0.004, 0.001, 0.0003, 0.0001, 0.00003, 0.00001):
        grid = ((a + i*step, b + j*step) for i in range(-3, 4) for j in range(-3, 4))
        _, a, b = max((min(z - u*x - v*y for x, y, z in points), u, v) for u, v in grid)
    normal = unit((-a, -b, 1))
    ey = unit(cross(normal, (1, 0, 0)))
    ex = cross(ey, normal)
    height = min(dot(normal, p) for p in points)
    # The outer row of physical LEDs has one recessed point. It contributes
    # to the radius but must not lift the plane above the lowest LEDs.
    rim = [(dot(ex, p), dot(ey, p)) for p in points
           if dot(normal, p) - height <= (0.002 if leds else 0.0001)]
    count = len(rim)
    require(count == 7 if leds else count >= 40, "incomplete ring support")
    mx, my = (sum(axis) / count for axis in zip(*rim))
    dx, dy = zip(*((x - mx, y - my) for x, y in rim))
    rr = [x*x + y*y for x, y in zip(dx, dy)]
    xx, xy, yy = dot(dx, dx), dot(dx, dy), dot(dy, dy)
    det = xx * yy - xy * xy
    require(det > 1e-8, "degenerate ring")
    cx = mx + (dot(dx, rr)*yy - dot(dy, rr)*xy) / (2*det)
    cy = my + (dot(dy, rr)*xx - dot(dx, rr)*xy) / (2*det)
    radius = sum(math.hypot(x - cx, y - cy) for x, y in rim) / count
    require(0.03 < radius < 0.06 and normal[2] > .8, "unexpected ring geometry")
    return Ring(normal, add(add(mul(ex, cx), mul(ey, cy)), mul(normal, height)), radius)


def reference(leds):
    """Convert body-space factory markers to the grip frame provided by ODM."""
    grip = controller_frames()["grip"]
    inv = (*mul(grip[:3], -1), grip[3])
    return fit([rotate(inv, sub(p, grip[4:])) for p in leds], leds=True)


def error(ring, target):
    angle = math.degrees(math.atan2(math.hypot(*cross(ring.normal, target.normal)),
                                    dot(ring.normal, target.normal)))
    return {"angle_deg": round(angle, 5), "center_mm": round(1000 * math.dist(ring.center, target.center), 4),
            "delta_xyz_mm": [round(x*1000, 4) for x in sub(ring.center, target.center)]}


def register(raw, target):
    """Use the shortest rigid rotation. A circle does not constrain twist about its normal."""
    doc, buf = unpack(raw)
    node, points = body(doc, buf)
    source = fit(points)
    q = unit((*cross(source.normal, target.normal), 1 + dot(source.normal, target.normal)))
    node["rotation"] = compose(q, node["rotation"])
    node["translation"] = add(target.center, rotate(q, sub(node["translation"], source.center)))
    return pack(doc, buf)


def verify(original, result, target):
    """Re-read serialized joints and refit the actual vertices. No mesh or skin edits."""
    doc, buf = unpack(original)
    new, data = unpack(result)
    node, prior = body(doc, buf)
    updated, current = body(new, data)
    before = fit(prior)
    after = fit(current)
    for field in ("translation", "rotation"):
        node[field] = updated[field]
    require(doc == new and buf == data, "modified outside grip transform")
    residual = error(after, target)
    require(residual["angle_deg"] < 0.01 and residual["center_mm"] < 0.15
            and abs(before.radius - after.radius) < 0.00015, "registration outside tolerance")
    return {"before": error(before, target), "after": residual,
            "radius_mm": round(1000 * after.radius, 3), "s1154_radius_mm": round(1000 * target.radius, 3)}
