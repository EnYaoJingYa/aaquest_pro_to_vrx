"""Measure OVR TimeWarp completion from an Android atrace gfx sync text capture."""

import argparse
import json
from math import ceil
from pathlib import Path
import re

BUFFER = re.compile(r"OVR::TimeWarp-(\d+).*?\s(\d+\.\d+): tracing_mark_write: B\|\d+\|(dequeueBuffer|queueBuffer|eglSwapBuffers)\b")
FENCE = re.compile(r"\s(\d+\.\d+): dma_fence_(init|signaled): driver=kgsl-timeline .*?"
                   r"-OVR::TimeWarp\((\d+)\) context=(\d+) seqno=(\d+)")


SYNC = re.compile(r"\s(\d+\.\d+): tracing_mark_write: trace_event_clock_sync: realtime_ts=(\d+)")
DISPLAY = re.compile(r"^\s*(\d{10}\.\d+)\s+(\d+)\s+\d+\s+\w\s+.*?"
                     r"(VRX timing ACK (?:on|off): [^\r\n]*|Opened /sys/class/drm/sde-crtc-0/vsync_event"
                     r"|VrxCompat sde [^\r\n]*|Slice tear due to CPU delay[^\r\n]*"
                     r"|Nonsensical slice time[^\r\n]*|Failed to get Vsync timing[^\r\n]*|Vsync::(?:Init|Shutdown))")


def correlate(log, anchors, frames):
    """Place epoch log events in the trace window. Never infer ACK state from silence."""
    if len(anchors) != 1:
        raise ValueError("Need one realtime_ts marker from the same capture")
    offset = anchors[0]
    first, last = min(start for start, _, _ in frames), max(end for _, end, _ in frames)
    events = []
    cadence = []
    for line in log:
        match = DISPLAY.search(line)
        if not match:
            continue
        stamp, pid, event = match.groups()
        clock = float(stamp) - offset
        tick = re.fullmatch(r"VrxCompat sde n=(\d+) now=(\d+) vs=(\d+) dt=(\d+)", event)
        if tick:
            index, now, vsync, period = map(int, tick.groups())
            # Use the producer clock, not the time that logd printed a buffered message.
            clock = now / 1e9
            if vsync <= now and period > 0 and first <= clock <= last:
                cadence.append({"n": index, "vsync_ns": vsync, "period_ns": period,
                                "sample_age_ns": now - vsync})
        if first <= clock <= last:
            events.append({"since_first_frame_ms": round((clock - first) * 1000, 3),
                           "pid": int(pid), "event": event})
    return {"events_in_frame_window": events, "window_ms": round((last-first)*1000, 3),
            "sde_samples": cadence, "physical_scanout_verified": False}


def advancing_frames(snapshots, frames, cadence):
    """Bracket complete GPU work by observed head progression, never extrapolate."""
    from audit_tracking_sessions import HeadProgress

    progress = HeadProgress()
    boots = set()
    for raw in snapshots:
        if not raw.strip():
            continue
        sample = json.loads(raw)
        if sample.get("boot_id"):
            boots.add(sample["boot_id"])
        valid = bool(re.search(r"Tracking Level: 6DOF \(PT=1, PV=1, OT=1, OV=1\)\s+Valid: Yes", sample["h"]))
        progress.feed(sample, valid)
    if len(boots) > 1:
        raise ValueError("Multiple boots in tracking samples")
    matches = []
    for start, submit, end in frames:
        windows = [w for w in progress.windows if w[0] <= start <= min(submit, end) and max(submit, end) <= w[1]]
        if len(windows) != 1:
            continue
        # A sparse SDE sample is only a nearby event, never a present fence.
        stamps = [r["vsync_ns"] for r in cadence if 0 <= end*1e9 - r["vsync_ns"] <= r["period_ns"]]
        matches.append({"head_bracket_s": list(windows[0][2:]), "dequeue_s": start, "queue_s": submit,
                        "gpu_fence_s": end, "nearby_sde_ns": max(stamps, default=None)})
    return {"bracketed_frames": len(matches), "unclassified_frames": len(frames)-len(matches),
            "frames": matches, "physical_scanout_verified": False, "per_frame_pose_verified": False}


def timing(lines, log=None, snapshots=None):
    """Match queue operations by thread, then GPU completion by fence identity."""
    starts, queued, pending = {}, {}, {}
    swapping, before_queue, signaled = set(), {}, {}
    early = 0

    def complete(key, end):
        nonlocal early
        start, submit = pending.pop(key)
        if start <= min(submit, end):
            # An already signaled KGSL fence can precede queueBuffer. Retain
            # the signed offset, never move GPU completion to the next frame.
            early += int(end < submit)
            frames.append((start, end, key[0]))
            timeline.append((start, submit, end))
            samples.append((submit - start, end - submit, end - start))
    samples, anchors, frames, timeline = [], [], [], []
    total = 0
    for line in lines:
        if log is not None and "realtime_ts=" in line:
            sync = SYNC.search(line)
            if sync:
                anchors.append(int(sync[2]) / 1000 - float(sync[1]))
        if "OVR::TimeWarp" not in line:
            continue
        event = BUFFER.search(line)
        if event:
            tid, stamp, name = event.groups()
            if name == "dequeueBuffer":
                # libgui nests the producer's call within the EGL wrapper.
                if tid not in starts or tid in swapping:
                    total += 1
                    starts[tid] = float(stamp)
                    queued.pop(tid, None)
                    swapping.discard(tid)
                    signaled.pop(before_queue.pop(tid, None), None)
            elif name == "eglSwapBuffers":
                if tid in starts:
                    swapping.add(tid)
            elif tid in starts:
                pair = starts.pop(tid), float(stamp)
                swapping.discard(tid)
                key = before_queue.pop(tid, None)
                if key is None:
                    queued[tid] = pair
                else:
                    pending[key] = pair
                    if key in signaled:
                        complete(key, signaled.pop(key))
            continue
        event = FENCE.search(line)
        if event:
            stamp, kind, tid, context, sequence = event.groups()
            key = tid, context, sequence
            if kind == "init" and tid in queued:
                pending[key] = queued.pop(tid)
            elif kind == "init" and tid in swapping:
                before_queue[tid] = key
            elif kind == "signaled" and key in pending:
                complete(key, float(stamp))
            elif kind == "signaled" and before_queue.get(tid) == key:
                signaled[key] = float(stamp)
    if not samples:
        raise ValueError("No complete OVR::TimeWarp buffer and KGSL fence pairs")
    report = {"completed": len(samples), "incomplete": total - len(samples)}
    report["signaled_before_queue"] = early
    for name, values in zip(("dequeue_to_queue_ms", "queue_to_fence_ms", "dequeue_to_fence_ms"), zip(*samples)):
        ordered = sorted(values)
        report[name] = {f"p{q}": round(ordered[ceil(len(ordered) * q / 100) - 1] * 1000, 3)
                        for q in (50, 95, 99, 100)}
    # Completion latency and spacing are separate. A slower fence need not
    # imply a missed frame. Ignore extra fence signals at capture boundaries.
    for name, column in (("dequeue_spacing_ms", 0), ("queue_spacing_ms", 1), ("fence_spacing_ms", 2)):
        threads = {}
        for pair, frame in zip(frames, timeline):
            threads.setdefault(pair[2], []).append(frame[column])
        gaps = []
        for stamps in threads.values():
            stamps.sort()
            gaps.extend((b - a) * 1000 for a, b in zip(stamps, stamps[1:]))
        gaps.sort()
        if gaps:
            report[name] = {f"p{q}": round(gaps[ceil(len(gaps) * q / 100) - 1], 3)
                            for q in (50, 95, 100)}
    if log is not None:
        report["display"] = correlate(log, anchors, frames)
    if snapshots is not None:
        report["tracking"] = advancing_frames(snapshots, timeline, report.get("display", {}).get("sde_samples", []))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--epoch-log", type=Path, help="Same-session adb logcat -v epoch")
    parser.add_argument("--tracking", type=Path, help="Same-boot tracking.jsonl with device dump timestamps")
    args = parser.parse_args()
    rows = args.tracking.read_text("utf8").splitlines() if args.tracking else None
    with args.trace.open(encoding="utf-8", errors="replace") as stream:
        if args.epoch_log:
            with args.epoch_log.open(encoding="utf-8", errors="replace") as log:
                print(json.dumps(timing(stream, log, rows), indent=2))
        else:
            print(json.dumps(timing(stream, snapshots=rows), indent=2))
