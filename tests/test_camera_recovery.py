"""Execute production camera recovery branches with injected SDK and FMQ failures."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest

from test_controller_registration import NDK, ROOT, IDENTITY, execute

SOURCE = ROOT / "src/system_ext/camera_backend/sources"
sys.path.insert(0, str(ROOT / "src/system_recovery/camera_catalog"))
from generate_camera_catalog import current_catalog


def body(name, signature, end):
    text = (SOURCE / name).read_text(encoding="utf8")
    start = text.index(signature)
    return text[start:text.index(end, start)]


def compile_probe(folder):
    first = body("vrx_meta_camera_fmq_source.h", "struct IotPublicationProgress", "// Continuous Lenovo")
    exposure = body("vrx_meta_camera_fmq_source.cpp", "constexpr bool ExposureCenter(",
                    "\n}\n}")
    reader = body("vrx_qvr_camera.cpp", "constexpr int TrackingReadStatus(", "constexpr bool RetryDroppedFrame(")
    stall = body("vrx_meta_camera_stream.cpp", "constexpr bool StalledReader(", "\n}\n}")
    native = body("vrx_meta_camera_fmq_source.cpp", "int MetaCameraFmqSource::DrainReturned()",
                  "int MetaCameraFmqSource::PeerDisconnected()")
    deadline = body("vrx_meta_color_endpoint.cpp", "struct ColorDeadline", "bool Transient(")
    color = body("vrx_meta_color_endpoint.cpp", "                if (source_->ReleaseFailed() || stalled)",
                 "                if (Transient(status))")
    budget = body("vrx_meta_color_endpoint.cpp", "                    if (release_reopens &&",
                  "                    if (!frames")
    draws = body("vrx_gpu_yuv_copy.cpp", "    glBindFramebuffer(GL_FRAMEBUFFER, state.framebuffer);",
                 "    time_us = static_cast")
    fixture = (Path(__file__).parent / "camera_recovery/probe.cpp").read_text(encoding="utf8")
    cpp = folder / "camera.cpp"
    cpp.write_text(fixture.replace("// FIRST_FRAME", first)
                   .replace("// NATIVE", exposure + "\n}\n" + reader + deadline + stall + "\n}\n" + native).replace("// COLOR", color)
                   .replace("// DRAWS", draws).replace("// BUDGET", budget), encoding="utf8")
    elf = folder / "camera.elf"
    subprocess.run([
        NDK / "bin/clang++.exe", "--target=aarch64-linux-android32", "-std=c++20", "-O2",
        "-fno-stack-protector", "-ffreestanding", "-fno-exceptions", "-fno-rtti",
        "-nostdlib", "-static", "-Wl,-e,probe", cpp, "-o", elf,
    ], check=True, env=dict(os.environ, TMP=str(folder), TEMP=str(folder)))
    return elf.read_bytes()


class CameraRecovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (ROOT / "out").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as folder:
            cls.elf = compile_probe(Path(folder))

    def check_case(self, case):
        code, _, _ = execute(self.elf, [IDENTITY], flags=case)
        self.assertEqual(code, 0, f"failure injection {case}, check {code}")

    def test_hand_camera_catalog_matches_production_for_either_exposure_phase(self):
        mode, combined = json.loads(current_catalog())["cameraSystems"]["worldTracking"]["modes"]
        self.assertEqual(mode["purposes"], combined["purposes"])
        slots = {p["name"]: p["slots"] for p in mode["purposes"]}
        self.assertEqual(slots["hand"], slots["iot"])
        self.assertEqual(slots["constellation"], [1, 3])
        self.assertEqual(slots["ambient_controller"], slots["iot"])
        mask = sum(1 << slot for slot in slots["hand"])
        code = r"""
#include "vrx_camera_slots.h"
using namespace vrx;
static_assert(VrxSlotMask("hand") == HAND_MASK);
static_assert(VrxSlotMask("iot") == HAND_MASK);
static_assert(VrxSlotMask("ambient_controller") == HAND_MASK);
static_assert(VrxSlotMask("constellation") == 0x0a);
static_assert(VrxSlotMask("active_slots") == 0x0f);
static_assert(VrxExposureSlot(HAND_MASK, -1, false) == -1);
static_assert([] {
    for (int phase : {0, 1}) {
        unsigned seen = 0, observed_ir = 0;
        for (int frame = 0; frame < 8; ++frame) {
            bool ir = (frame & 1) == phase;
            auto pulse = ir ? VrxFixedPulse(309344, 98) : VrxFixedPulse(2000000, 200);
            int slot = VrxExposureSlot(HAND_MASK, frame, pulse);
            int led = VrxExposureSlot(VrxSlotMask("constellation"), frame, pulse);
            if (!ir && led != -1) return false;
            if (ir) {
                if ((led != 1 && led != 3) || kVrxFrameTags[led] != 0) return false;
                observed_ir |= 1u << led;
            }
            if (ir && slot != -1) return false;
            if (!ir) {
                if ((slot != 0 && slot != 2) || kVrxFrameTags[slot] != 1) return false;
                seen |= 1u << slot;
            }
        }
        if (seen != HAND_MASK || observed_ir != 0x0a) return false;
    }
    return true;
}());
"""
        subprocess.run([NDK / "bin/clang++.exe", "--target=aarch64-linux-android32",
                        "-std=c++20", "-fsyntax-only", "-I", SOURCE, "-x", "c++", "-"],
                       input=code.replace("HAND_MASK", str(mask)), text=True, check=True)

    def test_capture_eio_preserves_recycle_and_resumes(self):
        self.check_case(1)

    def test_restart_budget_allows_no_loop(self):
        self.check_case(2)

    def test_stop_never_reopens(self):
        self.check_case(3)

    def test_recycle_failure_remains_fatal(self):
        self.check_case(4)

    def test_non_io_fault_drains_without_restart(self):
        self.check_case(5)

    def test_color_release_failure_reopens_once(self):
        self.check_case(6)

    def test_color_stop_cancels_recovery(self):
        self.check_case(7)

    def test_color_failures_are_bounded(self):
        self.check_case(8)

    def test_color_channel_error_is_terminal(self):
        self.check_case(9)

    def test_capture_reopen_failure_preserves_returns(self):
        self.check_case(10)

    def test_stereo_draws_have_one_completion(self):
        self.check_case(11)

    def test_partial_draw_still_finishes_before_release(self):
        self.check_case(12)

    def test_replenish_only_after_sustained_publication(self):
        self.check_case(13)

    def test_s1154_eio_then_einval_reopens_within_budget(self):
        self.check_case(14)

    def test_native_invalid_is_distinct_from_consumer_and_queue(self):
        self.check_case(15)

    def test_rearm_after_90_real_frame_sets(self):
        self.check_case(16)

    def test_stalled_reader_excludes_initial_grace_and_backpressure(self):
        self.check_case(17)

    def test_first_frame_deadline_requires_a_writable_pool(self):
        self.check_case(18)

    def test_no_rearm_without_sustained_returns(self):
        self.check_case(19)

    def test_discrete_aec_centers_and_strict_quest_limit(self):
        self.check_case(20)

    def test_future_missing_and_overflowing_exposure(self):
        self.check_case(21)

    def test_empty_native_ring_only_defers_before_acquire(self):
        self.check_case(22)

    def test_stalled_color_reopens_without_detaching_on_backpressure(self):
        self.check_case(23)

    def test_iot_missing_actual_commit_reopens_twice_and_clears_on_late_frame(self):
        self.check_case(24)

    def test_iot_backpressure_other_purposes_and_observation_gaps_never_escalate(self):
        for scenario in (25, 26, 27, 28, 29):
            with self.subTest(scenario=scenario):
                self.check_case(scenario)

    def test_iot_first_commit_during_transition_wins_over_timeout(self):
        self.check_case(30)

    def test_iot_native_error_budget_preserves_witness_only_for_startup(self):
        self.check_case(31)
        self.check_case(32)

    def test_worn_iot_detects_empty_channel_after_6102_commits(self):
        self.check_case(33)

    def test_worn_iot_respects_live_packets_backpressure_and_purpose(self):
        for scenario in (34, 35, 36, 39):
            with self.subTest(scenario=scenario):
                self.check_case(scenario)

    def test_worn_iot_rearms_only_after_both_publication_and_recycle(self):
        self.check_case(37)
        self.check_case(38)
