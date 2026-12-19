"""Offline smoke tests using only the project's Windows runtime."""

import json
import os
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).absolute().parents[1]
HOME = ROOT / "toolchain/local/python310"
PYTHON = HOME / "python.exe"


@unittest.skipUnless(os.name == "nt" and PYTHON.is_file(), "Local Windows runtime required")
class OfflineRuntimeTests(unittest.TestCase):
    def run_local(self, *args: str) -> str:
        env = {"SystemRoot": os.environ["SystemRoot"], "PATH": "",
               "PYTHONPATH": "invalid", "PYTHONHOME": "invalid"}
        result = subprocess.run(
            [str(PYTHON), "-I", "-B", *args], cwd=ROOT / "tests", env=env,
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_files(self):
        self.run_local("../tools/stage_python_runtime.py", "--verify")
        site = HOME / "Lib/site-packages"
        self.assertEqual({p.name for p in site.iterdir()}, {"unicorn", "unicorn-2.1.3.dist-info"})

    def test_local_engine(self):
        self.run_local("-c", """
import ctypes, importlib.metadata, sys
from pathlib import Path
import unicorn as uc
from unicorn.arm64_const import UC_ARM64_REG_X0
from unicorn.unicorn_py3.unicorn import uclib

home = Path(sys.executable).parent
assert sys.version_info[:3] == (3, 10, 6)
assert sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
assert Path(sys.prefix) == home and all(Path(p).is_relative_to(home) for p in sys.path)
assert uc.__version__ == importlib.metadata.version('unicorn') == '2.1.3'
package = home / 'Lib/site-packages/unicorn'
assert Path(uc.__file__).parent == package
dll = ctypes.create_unicode_buffer(32768)
assert ctypes.windll.kernel32.GetModuleFileNameW(ctypes.c_void_p(uclib._handle), dll, len(dll))
assert Path(dll.value) == package / 'lib/unicorn.dll', dll.value
cpu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
cpu.mem_map(0x1000, 0x1000)
cpu.mem_write(0x1000, bytes.fromhex('400580d2'))  # mov x0, #42
cpu.emu_start(0x1000, 0x1004, count=1)
assert cpu.reg_read(UC_ARM64_REG_X0) == 42
""")

    def test_build_list(self):
        lanes = json.loads(self.run_local("../tools/build_sources.py", "--list"))
        self.assertIn("system-art", {item["lane"] for item in lanes})


if __name__ == "__main__":
    unittest.main()
