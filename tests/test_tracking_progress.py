"""Execute the Android tracking monitor state machine on ARM64."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

from test_controller_registration import NDK, ROOT, IDENTITY, execute

SOURCE = ROOT / "src/system_ext/controller/gateway_native"


def compile_probe(folder):
    cpp = ROOT / "tests/tracking_progress.cpp"
    elf = folder / "tracking.elf"
    subprocess.run([
        NDK / "bin/clang++.exe", "--target=aarch64-linux-android32", "-std=c++20", "-O2",
        "-fno-stack-protector", "-ffreestanding", "-fno-exceptions", "-fno-rtti",
        "-nostdlib", "-I", SOURCE, "-static", "-Wl,-e,probe", cpp, "-o", elf,
    ], check=True, env=dict(os.environ, TMP=str(folder), TEMP=str(folder)))
    return elf.read_bytes()


class TrackingProgress(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (ROOT / "out").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as folder:
            cls.elf = compile_probe(Path(folder))

    def check_case(self, case):
        code, _, _ = execute(self.elf, [IDENTITY], flags=case)
        self.assertEqual(code, 0, f"failure injection {case}, check {code}")

    def test_runtime_fault_matrix(self):
        for case in range(11):
            with self.subTest(case=case):
                self.check_case(case)

    def test_budget_is_boot_owned_and_restricted(self):
        config = ROOT / "src/system_ext/config"
        text = (config / "build_system_ext_config.py").read_text(encoding="utf8")
        self.assertEqual(text.count("setprop sys.vrx.tracking_budget ready"), 1)
        self.assertIn("on boot\n    setprop sys.vrx.tracking_budget ready", text)
        action = text.split("on property:sys.vrx.tracking_recovery=1 && ", 1)[1].split("\n\n")[0]
        self.assertIn("sys.hmt.mounted=1", action)
        self.assertIn("init.svc.trackingservice=running", action)
        self.assertIn("sys.vrx.tracking_budget=ready", action)
        self.assertEqual(action.splitlines()[1:], ["    setprop sys.vrx.tracking_budget spent",
                                                  "    setprop sys.vrx.tracking_recovery 0",
                                                  "    restart trackingservice"])
        policy = (config / "policy/vrx_tracking_monitor.cil").read_text()
        self.assertNotIn("vrx_controller_scaffold vrx_tracking_budget_prop (property_service", policy)
        self.assertIn("vrx_controller_scaffold vrx_tracking_recovery_prop (property_service (set))", policy)
