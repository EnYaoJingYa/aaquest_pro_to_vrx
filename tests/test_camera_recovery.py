"""Execute production camera recovery branches with injected SDK and FMQ failures."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

from test_controller_registration import NDK, ROOT, IDENTITY, execute

SOURCE = ROOT / "src/system_ext/camera_backend/sources"


def body(name, signature, end):
    text = (SOURCE / name).read_text(encoding="utf8")
    start = text.index(signature)
    return text[start:text.index(end, start)]


def compile_probe(folder):
    reader = body("vrx_qvr_camera.cpp", "constexpr int TrackingReadStatus(", "constexpr bool RetryDroppedFrame(")
    stall = body("vrx_meta_camera_stream.cpp", "constexpr bool StalledReader(", "\n}\n}")
    native = body("vrx_meta_camera_fmq_source.cpp", "int MetaCameraFmqSource::DrainReturned()",
                  "int MetaCameraFmqSource::PeerDisconnected()")
    color = body("vrx_meta_color_endpoint.cpp", "                if (source_->ReleaseFailed())",
                 "                if (Transient(status))")
    budget = body("vrx_meta_color_endpoint.cpp", "                    if (release_reopens &&",
                  "                    if (!frames")
    draws = body("vrx_gpu_yuv_copy.cpp", "    glBindFramebuffer(GL_FRAMEBUFFER, state.framebuffer);",
                 "    time_us = static_cast")
    fixture = (Path(__file__).parent / "camera_recovery/probe.cpp").read_text(encoding="utf8")
    cpp = folder / "camera.cpp"
    cpp.write_text(fixture.replace("// NATIVE", reader + stall + "\n}\n" + native).replace("// COLOR", color)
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
