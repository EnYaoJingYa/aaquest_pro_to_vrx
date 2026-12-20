"""Compare local and world angular velocities against measured orientation changes."""
import argparse
import json
import math
from pathlib import Path
import re
from statistics import median


def rate(a, b, seconds, world):
    """Log of b * inverse(a) in world axes, or inverse(a) * b in body axes."""
    x, y, z = a[:3]
    u, v, w = b[:3]
    cross = (y*w-z*v, z*u-x*w, x*v-y*u)
    real = sum(i*j for i, j in zip(a, b))
    imag = [a[3]*b[i] - b[3]*a[i] + (1 if world else -1)*cross[i] for i in range(3)]
    length = math.hypot(*imag)
    if length == 0:
        return [0.0] * 3
    scale = math.copysign(2*math.atan2(length, abs(real))/(seconds*length), real)
    return [v*scale for v in imag]


def motion(lines):
    """Keep independent hand timelines. Exclude long gaps and near-static samples."""
    previous = [None, None]
    counts = [0, 0]
    errors = [[[], []], [[], []]]
    for line in lines:
        if "stream=sample hand=" not in line:
            continue
        data = {k: json.loads(v) for k, v in re.findall(r"(\w+)=([^\s]+)", line.split("stream=sample ")[1])}
        hand, t, q, w = (data[k] for k in ("hand", "t", "q", "w"))
        if (hand not in (0, 1) or not 0 < data["quality"] <= 1 or not 0 < data["measured"] <= t
                or len(q) != 4 or len(w) != 3 or not all(map(math.isfinite, q+w))
                or abs(math.hypot(*q)-1) > .01):
            raise ValueError("Invalid orientation sample")
        prior = previous[hand]
        previous[hand] = t, q, w
        counts[hand] += 1
        if not prior:
            continue
        dt = (t-prior[0])/1e9
        if dt <= 0:
            raise ValueError("Out-of-order timestamp")
        if dt >= .075 or math.hypot(*w) <= .35:
            continue
        mean = [(i+j)/2 for i, j in zip(prior[2], w)]
        for world in (False, True):
            errors[hand][world].append(math.dist(rate(prior[1], q, dt, world), mean))
    result = []
    for hand, (body, world) in enumerate(errors):
        result.append(dict(hand=hand, samples=counts[hand], moving_pairs=len(body),
                           median_body_error_rad_s=median(body) if body else None,
                           median_world_error_rad_s=median(world) if world else None))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", type=Path, nargs="+")
    args = parser.parse_args()
    print(json.dumps({p.name: motion(p.read_text(encoding="utf-8-sig").splitlines())
                      for p in args.logs}, indent=2))
