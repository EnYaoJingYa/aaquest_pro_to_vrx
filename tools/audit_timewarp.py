"""Measure OVR TimeWarp completion from an Android atrace gfx sync text capture."""

import argparse
import json
from math import ceil
from pathlib import Path
import re

BUFFER = re.compile(r"OVR::TimeWarp-(\d+).*?\s(\d+\.\d+): tracing_mark_write: B\|\d+\|(dequeueBuffer|queueBuffer)\b")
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


def timing(lines, log=None):
    """Match queue operations by thread, then GPU completion by fence identity."""
    starts, queued, pending = {}, {}, {}
    samples, anchors, frames = [], [], []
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
                total += 1
                starts[tid] = float(stamp)
                queued.pop(tid, None)
            elif tid in starts:
                queued[tid] = (starts.pop(tid), float(stamp))
            continue
        event = FENCE.search(line)
        if event:
            stamp, kind, tid, context, sequence = event.groups()
            key = tid, context, sequence
            if kind == "init" and tid in queued:
                pending[key] = queued.pop(tid)
            elif kind == "signaled" and key in pending:
                start, submit = pending.pop(key)
                end = float(stamp)
                if start <= submit <= end:
                    frames.append((start, end, tid))
                    samples.append((submit - start, end - submit, end - start))
    if not samples:
        raise ValueError("No complete OVR::TimeWarp buffer and KGSL fence pairs")
    report = {"completed": len(samples), "incomplete": total - len(samples)}
    for name, values in zip(("dequeue_to_queue_ms", "queue_to_fence_ms", "dequeue_to_fence_ms"), zip(*samples)):
        ordered = sorted(values)
        report[name] = {f"p{q}": round(ordered[ceil(len(ordered) * q / 100) - 1] * 1000, 3)
                        for q in (50, 95, 99, 100)}
    # Completion latency and spacing are separate. A slower fence need not
    # imply a missed frame. Ignore extra fence signals at capture boundaries.
    for name, column in (("dequeue_spacing_ms", 0), ("fence_spacing_ms", 1)):
        threads = {}
        for pair in frames:
            threads.setdefault(pair[2], []).append(pair[column])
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
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--epoch-log", type=Path, help="Same-session adb logcat -v epoch")
    args = parser.parse_args()
    with args.trace.open(encoding="utf-8", errors="replace") as stream:
        if args.epoch_log:
            with args.epoch_log.open(encoding="utf-8", errors="replace") as log:
                print(json.dumps(timing(stream, log), indent=2))
        else:
            print(json.dumps(timing(stream), indent=2))
