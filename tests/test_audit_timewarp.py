"""Check that capture boundaries and out-of-order completions cannot shift frame matching."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from audit_timewarp import timing


class TimewarpTraceTests(unittest.TestCase):
    def test_fence_identity(self):
        thread = "OVR::TimeWarp-7 ( 1) [001] .... "
        stream = "driver=kgsl-timeline timeline=gpu-OVR::TimeWarp(7) context=89 seqno="
        lines = [
            "worker 1.000: dma_fence_signaled: " + stream + "1",
            thread + "1.001: tracing_mark_write: B|1|dequeueBuffer",
            thread + "1.002: tracing_mark_write: B|1|queueBuffer",
            thread + "1.003: dma_fence_init: " + stream + "2",
            thread + "1.004: tracing_mark_write: B|1|dequeueBuffer",
            thread + "1.005: tracing_mark_write: B|1|queueBuffer",
            thread + "1.006: dma_fence_init: " + stream + "3",
            "worker 1.007: dma_fence_signaled: " + stream.replace("89", "90") + "2",
            "worker 1.008: dma_fence_signaled: " + stream + "3",
            "worker 1.009: dma_fence_signaled: " + stream + "2",
            thread + "1.010: tracing_mark_write: B|1|dequeueBuffer",
        ]
        result = timing(lines)
        self.assertEqual((result["completed"], result["incomplete"]), (2, 1))
        self.assertEqual(result["dequeue_to_fence_ms"]["p50"], 4)
        self.assertEqual(result["dequeue_to_fence_ms"]["p100"], 8)
        self.assertEqual(result["dequeue_spacing_ms"]["p50"], 3)
        self.assertEqual(result["fence_spacing_ms"]["p100"], 1)

    def test_synchronized_epoch_window(self):
        lines = [
            "worker 1.000: tracing_mark_write: trace_event_clock_sync: realtime_ts=1797762997000",
            "OVR::TimeWarp-7 ( 1) [001] .... 1.001: tracing_mark_write: B|1|dequeueBuffer",
            "OVR::TimeWarp-7 ( 1) [001] .... 1.002: tracing_mark_write: B|1|queueBuffer",
            "worker 1.003: dma_fence_init: driver=kgsl-timeline gpu-OVR::TimeWarp(7) context=3 seqno=1",
            "worker 1.009: dma_fence_signaled: driver=kgsl-timeline gpu-OVR::TimeWarp(7) context=3 seqno=1"]
        log = ["1797762996.900 111 222 I Vsync : Vsync::Init",
               "1797762997.004 111 222 I VrxDisplay : VRX timing ACK off: cadence",
               "1797762997.008 111 222 I VrxDisplay : VRX timing ACK on: SDE cadence confirmed"]
        report = timing(lines, log)
        events = report["display"]["events_in_frame_window"]
        self.assertEqual([e["since_first_frame_ms"] for e in events], [3, 7])
        self.assertEqual(events[0]["event"], "VRX timing ACK off: cadence")
        for bad in (lines[1:], lines + lines[:1]):
            with self.assertRaises(ValueError):
                timing(bad, log)

    def test_sde_sample_uses_producer_time(self):
        from audit_timewarp import correlate
        log = ["1797762998.001 111 222 I VrxDisplay : VrxCompat sde n=8 now=1004000000 vs=1000000000 dt=11111000",
               "1797762997.004 111 222 W CompositorVR : Slice tear due to CPU delay: 0.006"]
        report = correlate(log, [1797762996], [(1.001, 1.009, "222")])
        self.assertEqual(len(report["events_in_frame_window"]), 2)
        self.assertEqual(report["sde_samples"][0]["sample_age_ns"], 4000000)
        self.assertFalse(report["physical_scanout_verified"])

    def test_same_boot_progress_only(self):
        import json
        from audit_timewarp import advancing_frames
        def row(t, head, boot="one"):
            return json.dumps(dict(boot_id=boot, session=11, progress=dict(head_s=head, device_s=t, engine="Running"),
                                   h="mWakefulness=Awake\nTracking Level: 6DOF (PT=1, PV=1, OT=1, OV=1) Valid: Yes"))
        samples = [row(5, 5), row(7, 7), row(9, 7), row(11, 7)]
        frames = [(6, 6.001, 6.002), (7.1, 7.2, 7.3), (6.99, 7, 7.01)]
        result = advancing_frames(samples, frames, [{"vsync_ns": 6000000000, "period_ns": 11111000}])
        self.assertEqual(result["bracketed_frames"], 1)
        self.assertEqual(result["frames"][0]["nearby_sde_ns"], 6000000000)
        # GPU completion may precede BLAST queueing. Both must be in the
        # same valid head-motion window, including the late submit.
        swaps = [(6.0, 6.4, 6.2), (6.0, 7.2, 6.2), (6.0, 6.2, 5.9)]
        self.assertEqual(advancing_frames(samples, swaps, [])["bracketed_frames"], 1)
        self.assertEqual(advancing_frames([], frames, [])["unclassified_frames"], 3)
        with self.assertRaisesRegex(ValueError, "Multiple boots"):
            advancing_frames(samples + [row(13, 12, "other")], frames, [])

    def test_blast_swap_fence_precedes_queue(self):
        thread = "OVR::TimeWarp-7 ( 1) [001] .... "
        stream = "driver=kgsl-timeline timeline=gpu-OVR::TimeWarp(7) context=89 seqno=4"
        result = timing([
            thread + "1.000: tracing_mark_write: B|1|dequeueBuffer",
            thread + "1.001: tracing_mark_write: B|1|dequeueBuffer",
            thread + "1.002: tracing_mark_write: B|1|eglSwapBuffers",
            thread + "1.003: dma_fence_init: " + stream,
            "worker 1.004: dma_fence_signaled: " + stream,
            thread + "1.005: tracing_mark_write: B|1|queueBuffer",
            thread + "1.006: tracing_mark_write: B|1|queueBuffer",
        ])
        self.assertEqual((result["completed"], result["incomplete"]), (1, 0))
        self.assertEqual(result["signaled_before_queue"], 1)
        self.assertEqual(result["dequeue_to_fence_ms"]["p50"], 4)
        self.assertEqual(result["queue_to_fence_ms"]["p50"], -1)

    def test_no_completed_frames(self):
        with self.assertRaises(ValueError):
            timing(["FPS=90/90 Tear=0"])
