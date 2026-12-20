"""Check the head-to-controller distance invariant in a single VRX service log."""
import argparse
import json
import math
from pathlib import Path
import re

# The service rounds four 3D positions to millimetres. Each can contribute
# at most sqrt(3)*0.5 mm to the difference of the two distances.
ROUNDING_MM = 2 * math.sqrt(3) + 0.01


class TrackingTrace:
    """Correlate each dropout with upstream events, never infer a missing frame from log loss."""
    def __init__(self):
        self.previous = None
        self.last_state = {}
        self.gaps = []
        self.image_warnings = []
        self.resumptions = []
        self.losses = []
        self.recovered = [0, 0]

    def read(self, number, line):
        if "SCTRL" in line:
            warning = re.search(r"Image delta time is abnormal:\s*([0-9]+(?:\.[0-9]+)?)", line)
            if warning:
                self.image_warnings.append({"line": number, "interval_ms": round(float(warning[1])*1000, 3)})
            frame = re.search(r"\bFrame (\d+): (\d+)", line)
            if frame:
                index, capture = map(int, frame.groups())
                if self.previous:
                    n, t, start = self.previous
                    if index == n + 1 and capture - t >= 100_000_000:
                        self.gaps.append((start, number, round((capture-t)/1e6, 3)))
                self.previous = index, capture, number
            state = re.search(r"Controller([01]) status: (\w+)", line)
            if state:
                # SCTRL index 0 = type 1 = right. App hand 0 is left.
                self.last_state[1-int(state[1])] = state[2]
        event = re.search(r"\b(pose_timeout|pose_loss|OEM pose resumed) hand=([01])\b", line)
        if not event:
            return
        hand = int(event[2])
        if event[1] == "OEM pose resumed":
            self.recovered[hand] += 1
            gap = re.search(r"gapMs=(\d+) captureDeltaNs=(\d+)", line)
            if gap:
                self.resumptions.append({"line": number, "hand": hand, "gap_ms": int(gap[1]),
                                         "capture_interval_ms": round(int(gap[2])/1e6, 3)})
            return
        self.losses.append({"line": number, "hand": hand, "event": event[1],
                            "last_sctrl": self.last_state.get(hand)})

    def summary(self):
        for event in self.losses:
            for start, end, gap in self.gaps:
                if start < event["line"] < end:
                    event["image_gap_ms"] = gap
                    break
        return {"loss_count": len(self.losses), "losses": self.losses[:50],
                "reported_recoveries": self.recovered,
                "resumptions": self.resumptions[:100],
                "sctrl_image_warnings": self.image_warnings[:100],
                "sctrl_image_gaps_ms": [gap for _, _, gap in self.gaps[:50]]}


def check_local_points(fields):
    """Verify the measured S1154 body/grip/aim triangle in head coordinates."""
    hand, target = int(fields["hand"]), int(fields["target"])
    if hand not in (0, 1) or target <= 0:
        raise ValueError
    body, grip, aim = [tuple(map(float, fields[k].split(","))) for k in ("body", "grip", "aim")]
    if any(len(p) != 3 or not all(map(math.isfinite, p)) for p in (body, grip, aim)):
        raise ValueError
    # Both S1154 sides have grip (0,-12,8) mm and aim (5,0,0) mm.
    # Each component has up to 0.05 mm of print rounding at each endpoint.
    lengths = (math.dist(body, grip), math.dist(body, aim), math.dist(grip, aim))
    expected = (math.hypot(12, 8), 5, math.hypot(5, 12, 8))
    if any(abs(x*1000-y) > .18 for x, y in zip(lengths, expected)):
        raise ValueError
    left, right = map(float, fields["side_y"].split(","))
    if not (abs(left) <= 1.00001 and abs(right) <= 1.00001 and abs(left-right) <= .00002):
        raise ValueError
    return hand, target, math.hypot(*body)


def inspect_lines(lines, *, allow_legacy=False, required_hand=None):
    errors = []
    trace = TrackingTrace()
    sides = [0, 0]
    counts = [0, 0]
    peaks = [0.0, 0.0]
    last_target = [0, 0]
    missing_times = 0
    rejected = 0
    local_time = [0, 0]
    local_range = [[], []]
    for number, line in enumerate(lines, 1):
        trace.read(number, line)
        if "controller pose align hand=" in line and "result=-116 " in line:
            rejected += 1  # ESTALE, rate-limited log, not an exact frame count.
        if "VrxCompat local hand=" in line:
            try:
                hand, target, distance = check_local_points(dict(re.findall(r"(\w+)=([^\s]+)", line)))
                if target <= local_time[hand]:
                    raise ValueError
                local_time[hand] = target
                local_range[hand].append(distance)
            except (KeyError, ValueError):
                errors.append([number, "invalid_local_calibration_record"])
            continue
        if "controller align hand=" not in line:
            continue
        fields = dict(re.findall(r"(\w+)=([^\s]+)", line))
        try:
            hand = int(fields["hand"])
            if hand not in (0, 1) or fields["source"] != "quest-qvr":
                raise ValueError
            positions = []
            for key in ("quest_head", "lenovo_head", "raw_body", "final_body"):
                xyz = tuple(map(float, fields[key].split(",")))
                if len(xyz) != 3 or not all(map(math.isfinite, xyz)):
                    raise ValueError
                positions.append(xyz)
            quest, vrx, raw, final = positions
            difference = abs(math.dist(quest, final) - math.dist(vrx, raw)) * 1000
            if not math.isfinite(difference):
                raise ValueError
            side_key = "head_side_y" if "head_side_y" in fields else "side_y"
            if side_key in fields:
                raw_y, final_y = map(float, fields[side_key].split(","))
                if not all(abs(v) <= 1.000002 for v in (raw_y, final_y)):
                    raise ValueError
                if abs(raw_y - final_y) > 0.000002:
                    errors.append([number, "head_relative_roll_changed" if side_key == "head_side_y"
                                   else "gravity_changed"])
                sides[hand] += 1
            if "target_ns" in fields:
                target = int(fields["target_ns"])
                if target <= last_target[hand]:
                    errors.append([number, "non_increasing_target"])
                last_target[hand] = target
            else:
                missing_times += 1
            counts[hand] += 1
            peaks[hand] = max(peaks[hand], difference)
            if difference > ROUNDING_MM:
                errors.append([number, "non_rigid_distance"])
        except (KeyError, ValueError):
            errors.append([number, "invalid_alignment_record"])
    if (min(counts) if required_hand is None else counts[required_hand]) == 0:
        errors.append([None, "missing_hand"])
    if missing_times and (not allow_legacy or missing_times != sum(counts)):
        errors.append([None, "missing_target_time"])
    if any(sides) and sides != counts:
        errors.append([None, "partial_gravity_evidence"])
    return {"passed": not errors and not trace.losses, "geometry_passed": not errors,
            "local_points_by_hand": [len(r) for r in local_range],
            "source_body_range_m": [[round(min(r), 4), round(max(r), 4)] if r else None
                                    for r in local_range],
            "tracking": trace.summary(), "gravity_samples_by_hand": sides, "samples_by_hand": counts,
            "max_distance_change_mm": [round(x, 4) for x in peaks],
            "missing_target_times": missing_times, "stale_rejection_log_lines": rejected,
            "errors": errors[:10], "error_count": len(errors), "physical_alignment_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="UTF-8 logcat from one controller service session")
    parser.add_argument("--allow-legacy", action="store_true", help="Accept logs without target_ns")
    parser.add_argument("--hand", choices=("left", "right"),
                        help="Require geometry samples for one hand. Still report loss on either side.")
    args = parser.parse_args()
    with args.log.open(encoding="utf-8-sig", errors="replace") as stream:
        report = inspect_lines(stream, allow_legacy=args.allow_legacy,
                               required_hand={"left": 0, "right": 1}.get(args.hand))
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
