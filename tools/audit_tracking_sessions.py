"""Correlate Quest tracking transitions with VRX camera faults in local logs."""

import argparse
import collections
import json
from pathlib import Path
import re


class PassthroughTrace:
    """Temporal association only. A committed camera pair does not prove scanout."""

    def __init__(self):
        self.attempts = []
        self.current = None

    def feed(self, ts, line):
        if self.current and not 0 <= ts - self.current["start"] <= 5:
            self.current = None
        if "MR button pressed" in line:
            self.current = dict(start=ts, source="button", stage="pressed")
            self.attempts.append(self.current)
        request = re.search(r"RequestPassthroughWithTriggerStatusAndMethod.*status: ([12]) and method: ([56])\b", line)
        if request:
            source = "button" if request[2] == "6" else "panel"
            if not self.current or source != self.current["source"] or self.current["stage"] != "pressed":
                self.current = dict(start=ts, source=source)
                self.attempts.append(self.current)
            self.current.update(request=ts, stage="enable_requested" if request[1] == "2" else "disable_requested")
        attempt = self.current
        if not attempt:
            return
        if "currently not allowed" in line or "Not allowing MR/VR switching" in line:
            attempt.update(stage="denied", denied=ts)
            self.current = None
        elif attempt["stage"] == "enable_requested" and "purpose=mr_monochrome" in line and "streamControl command=0 result=0" in line:
            attempt.update(stage="stream_started", stream=ts)
        elif attempt["stage"] == "stream_started":
            if "purpose=mr_monochrome" in line and "streamControl command=1" in line:
                attempt.update(stage="stopped_before_observed_commit")
                self.current = None
            elif "frames=2 native=" in line and "committed=1" in line:
                attempt.update(stage="pair_committed", pair=ts)
                self.current = None


class BoundaryTrace:
    """Correlate native v74 setup events with the actual draw-ray window."""

    def __init__(self):
        self.sessions = {}
        self.active = None
        self.ray = None

    def feed(self, ts, line):
        match = re.search(r"eventName\[oculus_boundary_set_up_events_(\w+)\]"
                          r".*?boundary_set_up_session_id\[(-?\d+)\]", line)
        if match:
            action, key = match.groups()
            if key != self.active:
                self.ray = None
            self.active = key
            row = self.sessions.setdefault(key, {"steps": [], "ray_windows": [], "timeouts": [0, 0],
                                                       "floor_events": [], "mode": "unknown"})
            row["steps"].append({"time": ts, "action": action})
            if action in ("switch_to_stationary", "complete_stationary"):
                row["mode"] = "stationary_preset"
            elif action in ("enter_draw_step", "complete_roomscale"):
                row["mode"] = "roomscale"
            if action in ("complete_stationary", "complete_roomscale", "cancel_setup"):
                self.active = self.ray = None
            return
        if self.active is None:
            return
        row = self.sessions[self.active]
        lost = re.search(r"pose_timeout hand=([01])\b", line)
        if lost:
            row["timeouts"][int(lost[1])] += 1
        flag = "SYSTEM_SHOULD_USE_GUARDIAN_RAY"
        if "Flags changed:" in line and " to " in line and flag in line:
            enabled = flag in line.rsplit(" to ", 1)[1]
            if enabled and self.ray is None:
                self.ray = {"start": ts, "end": None, "trigger_samples": [0, 0],
                            "peak_trigger": [None, None]}
                row["ray_windows"].append(self.ray)
            elif not enabled and self.ray is not None:
                self.ray.update(end=ts, seconds=round(ts - self.ray["start"], 3))
                self.ray = None
        # Samples come from the input bridge, not Guardian hit testing.
        # With diagnostics off, absence of samples says nothing about presses.
        if self.ray is not None:
            sample = re.search(r"VrxCompat input hand=([01])\b.*?trigger=(\d+(?:\.\d+)?)", line)
            if sample:
                hand, value = int(sample[1]), float(sample[2])
                self.ray["trigger_samples"][hand] += 1
                peaks = self.ray["peak_trigger"]
                peaks[hand] = max(peaks[hand] or 0, value)


class HeadProgress:
    """Use successive source stamps, never Cartesian motion or producer flags alone."""

    def __init__(self):
        self.last = None
        self.counts = collections.Counter()
        self.longest = 0.
        self.pending = None
        self.windows = []

    def feed(self, row, valid):
        head = row["h"]
        fields = row.get("progress") or {}
        match = re.search(r"\bTime:\s*(\d+(?:\.\d+)?)", head)
        pose = fields.get("head_s")
        if pose is None and match:
            pose = float(match[1])
        device = fields.get("device_s")
        clock = "device" if device is not None else "host"
        now = device if device is not None else row.get("sample_time")
        epoch = (clock, row.get("boot_id"), row.get("session"))
        if ("session" in row and row["session"] is None) or row.get("mounted") is False:
            self.counts["unknown"] += 1
            self.last = None
            return
        if "mWakefulness=Awake" not in head or fields.get("engine") == "Standby":
            self.last = None
            return
        if not valid or not pose or not now or fields.get("engine") not in (None, "Running"):
            self.counts["unknown"] += 1
            self.last = None
            return
        previous = self.last
        self.last = (epoch, now, pose, fields)
        # Allow 3 missed 2-second observations. A USB gap starts a new baseline.
        if (not previous or previous[0] != epoch or not 0 < now - previous[1] <= 6
                or pose < previous[2] or any(fields.get(k) is not None and
                    previous[3].get(k) is not None and fields[k] < previous[3][k]
                    for k in ("imu", "frames"))):
            self.pending = now
            self.counts["baseline"] += 1
            return
        if pose > previous[2]:
            if (clock == "device" and row.get("boot_id") and row.get("session") and
                    previous[3].get("engine") == fields.get("engine") == "Running" and
                    0 < pose - previous[2] <= 6):
                self.windows.append((previous[1], now, previous[2], pose))
            self.pending = now
            self.counts["advancing"] += 1
            return
        elapsed = now - self.pending
        self.longest = max(self.longest, elapsed)
        self.counts["frozen" if elapsed >= 3 else "unchanged"] += 1

    def report(self):
        return {"observations": dict(self.counts), "max_unchanged_s": round(self.longest, 3),
                "continuous_tracking_verified": False}


def audit(log, snapshots):
    passthrough = PassthroughTrace()
    boundary = BoundaryTrace()
    counts = collections.Counter()
    worst = {"Color": 0, "Grayscale": 0}
    starts = []
    guardian = []
    markers = {
        "Attempting to bypass setup and directly create": "stationary_bypass",
        "Completed AutoStationary Setup with floor height": "stationary_automatic",
        "Copying previous guardian info over due to shortened stationary setup": "stationary_shortened",
        "[SetFloorHeight] Set manual floor height": "manual_floor",
        "[SetFloorHeight] Set auto floor height": "automatic_floor",
        "[SetFloorHeight] Resetting Floor Height": "reset_floor",
        "carryover floor height": "carried_floor",
        "Using user-preferred floor height": "preferred_floor",
        "ANCHOR_QUERY_FAILED": "anchor_query_failed",
        "GARBAGE_ANCHORS_RETURNED": "invalid_anchors",
        "Skipping invalid anchorHandle": "invalid_anchor_handle",
        "Using default floor height": "fallback_floor",
        "No user-preferred floor height": "missing_floor_preference",
        "not found in the internalAnchor": "anchor_missing_from_store",
    }
    # Native v74 reports these immutable component requests even if the
    # preceding space discovery succeeded. They are distinct from localization.
    component_ids = {"4": "bounded_3d", "1000269000": "triangle_mesh"}
    component_events = collections.Counter()
    faults = []
    camera = []
    image_losses = []
    frame_reports = []
    # ADB can replay the buffer after a reconnect. Deduplicate only the
    # diagnostic records we count, retaining PID, TID and frame IDs.
    seen = set()
    for line in log:
        if not any(key in line for key in ("return worker stopped", "color pair frame=",
                                            "textures are invalid", "reopen=", "WatchdogProbe",
                                            "streamControl command=", "frames=2 native=",
                                            "MR button pressed", "pose_timeout hand=",
                                            "RequestPassthroughWithTriggerStatusAndMethod",
                                            "Not allowing MR/VR switching",
                                            "component enabled cannot be changed;",
                                            "Kicked off bulk re-registration",
                                            "oculus_boundary_set_up_events_", "VrxCompat input hand=",
                                            "SYSTEM_SHOULD_USE_GUARDIAN_RAY",
                                            "native read stopped", "fault stage=release",
                                            "native tracking stage=", "head session reset reason=",
                                            "Loss of 6DoF due to lack of image data",
                                            "FPS=", *markers)):
            continue
        if line in seen:
            continue
        seen.add(line)
        if not line.strip():
            continue
        try:
            timestamp = float(line.split(None, 1)[0])
        except ValueError:
            continue
        boundary.feed(timestamp, line)
        passthrough.feed(timestamp, line)
        # A native restart result only acknowledges Start, not image delivery.
        # Keep raw error, translated error and consumer backpressure separate.
        stage = re.search(r"native tracking stage=(\w[\w-]*)(?: raw=(-?\d+) status=(-?\d+))?", line)
        if stage:
            row = {"time": timestamp, "stage": stage[1]}
            if stage[2]:
                row.update(raw=int(stage[2]), status=int(stage[3]))
            camera.append(row)
        stopped = re.search(r"native read stopped stream=tracking result=(-?\d+)", line)
        if stopped:
            camera.append({"time": timestamp, "stage": "read_stop", "status": int(stopped[1])})
        restart = re.search(r"native capture fault=(-?\d+) reopen=(\d+) result=(-?\d+) retained=(\d+)", line)
        if restart:
            camera.append({"time": timestamp, "stage": "capture_fault", "status": int(restart[1]),
                           "attempt": int(restart[2]), "result": int(restart[3]), "retained": int(restart[4])})
        if "Loss of 6DoF due to lack of image data" in line:
            image_losses.append(timestamp)
        if "head session reset reason=" in line:
            counts["head_session_reset"] += 1
        frame = re.search(r"VrApi\s*: FPS=(\d+)/(\d+),.*?\bStale=(\d+)\b", line)
        if frame and abs(int(frame[1]) - int(frame[2])) <= 1 and int(frame[2]) == 90:
            frame_reports.append((timestamp, int(frame[3])))
        immutable = re.search(r"OpenXR_Anchor.*component enabled cannot be changed;\s*(\d+)", line)
        if immutable and immutable[1] in component_ids:
            component_events[component_ids[immutable[1]]] += 1
        if "Kicked off bulk re-registration" in line and "slam anchors" in line:
            counts["slam_anchor_reregistration"] += 1
        for marker, label in markers.items():
            if marker in line:
                counts[label] += 1
                row = {"time": timestamp, "event": label}
                floor = re.search(r"Using default floor height \((-?[\d.]+)\) recentered on HMD: (-?[\d.]+)", line)
                if floor:
                    row.update(relative_m=float(floor[1]), floor_m=float(floor[2]))
                height = re.search(r"(?:carryover floor height |Set (?:manual|auto) floor height to )"
                                   r"(-?\d+(?:\.\d+)?)", line)
                if height:
                    row.update(floor_m=float(height[1]))
                guardian.append(row)
                if boundary.active is not None and "floor" in label:
                    boundary.sessions[boundary.active]["floor_events"].append(row)
        if "MR button pressed, but currently not allowed" in line:
            counts["mr_button_denied"] += 1
        if "MR button pressed to " in line:
            counts["mr_button_request"] += 1
        if "Not allowing MR/VR switching" in line:
            counts["mr_runtime_guard_denied"] += 1
        if "RequestPassthroughWithTriggerStatusAndMethod" in line:
            # v74 sends method 6 from the physical button and 5 from the panel.
            request = re.search(r"status: ([12]) and method: ([56])\b", line)
            if request:
                source = "mr_button" if request[2] == "6" else "mr_panel"
                counts[source + ("_enable" if request[1] == "2" else "_disable")] += 1
        if "pose_timeout hand=" in line:
            counts["hand_timeout"] += 1
        if "native read stopped" in line:
            counts["native_read_stopped"] += 1
        if "fault stage=release" in line:
            counts["rgb_terminal_release_fault"] += 1
        if "return worker stopped result=" in line:
            counts["recycle_exit"] += 1
            faults.append(timestamp)
        if "color pair frame=" in line and "release=-" in line:
            counts["rgb_release_failed"] += 1
        if "textures are invalid" in line:
            counts["invalid_textures"] += 1
        if "reopen=" in line and ("native capture fault=" in line or "color release fault=" in line):
            counts["reopen_ok" if " result=0" in line else "reopen_failed"] += 1
        if "WatchdogProbe" in line:
            m = re.search(r"Frame (Color|Grayscale) delayed for (\d+)ms", line)
            if m:
                worst[m[1]] = max(worst[m[1]], int(m[2]))
        if "streamControl command=0 result=0" in line and "purpose=mr_monochrome" in line:
            starts.append({"time": timestamp, "commits": 0, "stop": None})
        if starts and starts[-1]["stop"] is None:
            if "frames=2 native=" in line and "committed=1" in line:
                starts[-1]["commits"] += 1
            if "streamControl command=1" in line and "purpose=mr_monochrome" in line:
                starts[-1]["stop"] = timestamp

    events = {}
    localizations = {}
    progress = HeadProgress()
    valid = 0
    samples = 0
    cached = collections.Counter()
    for raw in snapshots:
        if not raw.strip():
            continue
        row = json.loads(raw)
        head = row["h"]
        reported = bool(re.search(r"Tracking Level: 6DOF \(PT=1, PV=1, OT=1, OV=1\)\s+Valid: Yes", head))
        progress.feed(row, reported)
        if "mWakefulness=Awake" in head and "Tracking Level:" in head:
            samples += 1
            for side, data in row.get("controllers", {}).items():
                if (side in ("left", "right") and data.get("reported_valid") is True
                        and data.get("relative_age_ms", 0) > 250):
                    cached[side] += 1
            if reported:
                valid += 1
        for event in row["events"]:
            if event["event"] == "LocalizationAttempt":
                state = event.get("additional_data") or {}
                if isinstance(state.get("loc_success"), bool):
                    localizations[round(event["ts"] / 1e6, 2)] = state["loc_success"]
            if event["event"] != "HMD-Tracking Level Update":
                continue
            state = event.get("additional_data") or {}
            if state.get("new_level", "").lower() != "3dof":
                continue
            # TrackingService repeats its history with microsecond clock jitter.
            t = event["ts"] / 1_000_000
            events[round(t, 2), state["engine_state"]] = t
    transitions = [{"time": t, "engine": state,
                    "recycle_exits_prior_2s": sum(0 <= t - f <= 2 for f in faults)}
                   for (_, state), t in sorted(events.items())]
    # Compare the same reported frame-rate band on each side of the first
    # tracking stop. VrApi counters are not measurements of physical scanout.
    split = min((e["time"] for e in camera if e["stage"] == "read_stop"), default=None)
    stale = collections.defaultdict(collections.Counter)
    for t, value in frame_reports:
        group = "no_stop" if split is None else ("before_stop" if t < split else "from_stop")
        stale[group][value] += 1
    return {"awake_samples": samples, "reported_6dof_samples": valid,
            "head_progress": progress.report(), "to_3dof": transitions,
            "camera_events": camera,
            "image_losses": [{"time": t, "tracking_stops_prior_2s": sum(
                e["stage"] == "read_stop" and 0 <= t - e["time"] <= 2 for e in camera)}
                for t in image_losses],
            "vrapi_stale_histogram_89_91_of_90": dict(stale),
            "events": dict(counts), "max_watchdog_delay_ms": worst,
            "immutable_component_requests": dict(component_events),
            "awake_cached_controller_samples": dict(cached),
            "guardian": guardian[-100:], "boundary_verified": False,
            "boundary_sessions": list(boundary.sessions.values()),
            "localizations": [{"time": t, "success": ok} for t, ok in sorted(localizations.items())],
            "passthrough_attempts": passthrough.attempts, "passthrough_visible_verified": False,
            "monochrome_sessions": starts, "user_validation_required": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="ADB logcat -v epoch, including VrxMetaCameraSource:V")
    parser.add_argument("snapshots", type=Path, help="TrackingService JSONL snapshots with h and events")
    args = parser.parse_args()
    with args.log.open(encoding="utf8", errors="replace") as stream, args.snapshots.open(encoding="utf8") as rows:
        print(json.dumps(audit(stream, rows), indent=2))
