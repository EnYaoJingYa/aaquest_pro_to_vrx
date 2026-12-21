"""Measure stereo LED residuals against a live controller pose. No runtime correction."""
import argparse
import json
import math
import re
import statistics
import sys
from bisect import bisect_left
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_controller_alignment import factory_tracking_rig, _vector, _multiply


def add(a, b):
    return tuple(x+y for x, y in zip(a, b, strict=True))


def sub(a, b):
    return tuple(x-y for x, y in zip(a, b, strict=True))


def scale(v, k):
    return tuple(x*k for x in v)


def dot(a, b):
    return sum(x*y for x, y in zip(a, b, strict=True))


def rot(q, p):
    inv = (-q[0], -q[1], -q[2], q[3])
    return _multiply(_multiply(q, (*p, 0.)), inv)[:3]


def intersect(a, b):
    """Closest point of two unit rays. Reject parallel, rear and skew rays."""
    if not a or not b:
        return None
    o, u = a
    p, v = b
    c = dot(u, v)
    q = sub(p, o)
    denom = 1-c*c
    if denom < .003:
        return None
    x = (dot(q, u)-c*dot(q, v))/denom
    y = c*x-dot(q, v)
    if not (.10 < min(x, y) and max(x, y) < 1.4):
        return None
    l, r = add(o, scale(u, x)), add(p, scale(v, y))
    if math.dist(l, r) > .004:
        return None
    return scale(add(l, r), .5)


def center(rows):
    return tuple(statistics.median(v) for v in zip(*rows, strict=True))


def fit(pairs, predicted, *, tolerance=.009):
    """Translation consensus. Never reuse an eye detection or a marker."""
    votes = []
    for i, j, xyz in pairs:
        for k, guess in enumerate(predicted):
            delta = sub(xyz, guess)
            if math.hypot(*delta) < .15:
                votes.append((i, j, k, delta))
    if len(votes) > 750:
        return None
    def match(delta):
        used = (set(), set(), set())
        matches = []
        for dist, i, j, k, diff in sorted((math.dist(delta, d), i, j, k, d)
                                           for i, j, k, d in votes):
            if dist > tolerance:
                break
            if i in used[0] or j in used[1] or k in used[2]:
                continue
            for group, idx in zip(used, (i, j, k), strict=True):
                group.add(idx)
            matches.append(diff)
        return matches
    candidates = []
    for _, _, _, delta in votes:
        rows = match(delta)
        if len(rows) < 4:
            continue
        rows = match(center(rows))
        if len(rows) < 4:
            continue
        median = center(rows)
        rms = math.sqrt(sum(math.dist(median, row)**2 for row in rows)/len(rows))
        if rms <= .006:
            candidates.append((-len(rows), rms, median))
    if not candidates:
        return None
    candidates.sort()
    n, rms, xyz = candidates[0]
    if any(m == n and err < rms+.002 and math.dist(p, xyz) > .015 for m, err, p in candidates):
        return None
    return -n, rms, xyz


def spots(raw):
    if raw == '-':
        return ()
    points = [tuple(int(x)*.1 for x in pair.split(',')) for pair in raw.split(';')]
    if len(points) > 48 or any(len(p) != 2 for p in points):
        raise ValueError("Invalid spot sample")
    return tuple(points)


def inputs(lines):
    frames = {}
    readings = [{}, {}]
    for line in lines:
        m = re.search(r"VrxCompat (spots|registered|local|local_q|contact|delivery) ", line)
        if not m:
            continue
        f = dict(re.findall(r"(\w+)=([^\s]+)", line[m.end():]))
        if m[1] == "spots":
            # Multiple camera clients read one physical frame. Never count it twice.
            key = int(f["frame"])
            if key not in frames or int(f["peer"]) > 0 and not int(frames[key]["peer"]):
                frames[key] = f
        else:
            side = int(f["hand"])
            if side not in (0, 1):
                raise ValueError("Unknown controller side")
            readings[side].setdefault(int(f["target"]), {})[m[1]] = f
    return frames, readings


def bracket(targets, data, t):
    n = bisect_left(targets, t)
    if not n or n == len(targets):
        return None
    lo, hi = targets[n-1:n+1]
    if hi-lo > 180_000_000:
        return None
    a, b = data[lo], data[hi]
    if a["registered"]["epoch"] != b["registered"]["epoch"] or a["contact"]["ref"] != b["contact"]["ref"]:
        return None
    w = (t-lo)/(hi-lo)
    poses = {}
    for label, key, qkey in (("registered", "registered", "q"), ("local", "local_q", "body")):
        p, r = (_vector(row[label]["body"], 3) for row in (a, b))
        q, s = (_vector(row[key][qkey], 4) for row in (a, b))
        if math.dist(p, r) > .008 or abs(dot(q, s)) < .99965:
            return None
        q = add(scale(q, 1-w), scale(s, w if dot(q, s) >= 0 else -w))
        poses[label] = add(scale(p, 1-w), scale(r, w)), scale(q, 1/math.hypot(*q))
    return poses


def report(lines, hand):
    _, ray, markers = factory_tracking_rig()
    frames, readings = inputs(lines)
    data = readings[hand]
    targets = sorted(t for t, sample in data.items() if
                     {"registered", "local", "local_q", "contact", "delivery"} <= sample.keys()
                     and sample["delivery"]["ok"] == "1")
    rows, rejected = [], Counter()
    for frame, f in frames.items():
        mid, peer = int(f["mid"]), int(f["peer"])
        if not mid or not peer or abs(mid-peer) > 1000000:
            rejected["unpaired_exposure"] += 1
            continue
        xy = [spots(f[k]) for k in ("a10", "b10")]
        if min(map(len, xy)) < 4:
            rejected["few_spots"] += 1
            continue
        poses = bracket(targets, data, (mid+peer)//2)
        if not poses:
            rejected["no_still_bracket"] += 1
            continue
        a, b = ([ray(name, p) for p in pts] for name, pts in zip(("trackingA", "trackingB"), xy, strict=True))
        pairs = [(i, j, xyz) for i, u in enumerate(a) for j, v in enumerate(b)
                 if (xyz := intersect(u, v)) is not None]
        pos, q = poses["local"]
        match = fit(pairs, [add(pos, rot(q, p)) for p, _ in markers[hand]])
        if not match:
            rejected["no_unique_stereo_fit"] += 1
            continue
        count, rms, delta = match
        measured = add(pos, delta)
        row = {"frame": frame, "mid": mid, "count": count, "rms_mm": round(rms*1000, 2)}
        for key, (position, _) in poses.items():
            row[key+"_mm"] = [round(x*1000, 2) for x in sub(measured, position)]
        rows.append(row)
    return {"hand": hand, "frames": len(frames), "bracket_samples": len(targets),
            "rejected": dict(rejected), "matches": len(rows),
            "observed_minus_estimated_mm": {k: center([r[k+"_mm"] for r in rows])
                                            for k in ("local", "registered")} if rows else None,
            "physical_alignment_verified": False, "samples": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--hand", type=int, choices=(0, 1), required=True)
    args = parser.parse_args()
    with args.log.open(encoding="utf8", errors="replace") as log:
        print(json.dumps(report(log, args.hand), indent=2))
