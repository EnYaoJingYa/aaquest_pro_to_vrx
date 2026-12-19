"""Synthetic offline reference library tests. Never access the old workspace."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import archive_vrx_firmware as vrx
import collect_research as research
import index_reference as index
import reference_files as files


class ReferenceTests(unittest.TestCase):
    def test_portable_names(self):
        seen = set()
        self.assertEqual(files.component("Camera", seen), "Camera")
        for name in ("camera", "aux.A", "foo:bar", "bar.", "~vrx-test", "a" * 255):
            result = files.component(name, seen)
            self.assertTrue(result.startswith("~vrx-"))
            self.assertEqual(len(result), 69)
        for bad in ("", ".", "..", "x/y", "x\0"):
            with self.assertRaises(ValueError):
                files.component(bad, seen)

    def test_exclusive_no_substitution(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as root:
            path = Path(root) / "member"
            with self.assertRaises(ValueError):
                files.materialize(path, [b"abc"], 3, verify=True)
            want = hashlib.sha256(b"abc").hexdigest()
            self.assertEqual(files.materialize(path, [b"a", b"bc"], 3, verify=False), want)
            self.assertEqual(files.materialize(path, [b"abc"], 3, verify=True), want)
            for data in (b"abd", b"abcX", b"a"):
                with self.assertRaises(ValueError):
                    files.materialize(path, [data], 3, verify=False)
            self.assertEqual(path.read_bytes(), b"abc")
            other = path.with_suffix(".second")
            other.hardlink_to(path)
            with self.assertRaises(ValueError):
                files.materialize(other, [b"abc"], 3, verify=True)

    def test_short_source_removes_only_own_file(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as root:
            path = Path(root) / "member"
            with self.assertRaises(ValueError):
                files.materialize(path, [b"a"], 2, verify=False)
            self.assertFalse(path.exists())

    def test_forbidden_sources(self):
        for name in ("../src", "a/b/../c", "/ab", "f:/ok", "C:name", "doc/*", "a//b", "a/.", "dir/.git/x"):
            with self.assertRaises(ValueError):
                research.relative(name)
        for name in ("payload.bin", "firmware.img", "debug.key", "secret.jks", "scratch.o", "device.log"):
            self.assertFalse(research.allowed(name))
        for name in ("symbols.asm", "service.java", "analysis.gpr", "apex_payload.img", "classes.dex"):
            self.assertTrue(research.allowed(name))

    def test_no_historical_folder_needed_for_check(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as root:
            base = Path(root)
            folder = base / "analysis"
            folder.mkdir()
            (folder / "Controller.java").write_bytes(b"example")
            (folder / "exclude.java").write_bytes(b"excluded")
            (folder / "test.log").write_bytes(b"ignored")
            groups = [{"origin": "unconfirmed", "path": "analysis", "note": "test", "exclude": ["exclude.java"]}]
            dest = base / "local"
            with patch.object(research, "WORKSPACE", base), patch.object(research, "LOCAL", dest), \
                    patch.object(research, "groups", return_value=(groups, "test")):
                self.assertEqual(research.transfer("rom", plan=True)["files"], 1)
                self.assertFalse(dest.exists())
                result = research.transfer("rom")
                self.assertEqual(result["files"], 1)
                with patch.object(research, "WORKSPACE", base / "gone"):
                    self.assertEqual(research.verify_local("rom"), result)
                    (dest / "unconfirmed/reverse/analysis/Controller.java").write_bytes(b"changed")
                    with self.assertRaises(ValueError):
                        research.verify_local("rom")

    def test_firmware_scope(self):
        lock = json.loads(vrx.LOCK.read_text("utf-8"))
        self.assertEqual(set(lock["files"]), set(vrx.NAMES))
        self.assertEqual(len(vrx.NAMES), 54)
        for bad in ("persist.img", "userdata.img", "keystore.img", "../rawprogram0.xml"):
            with self.assertRaises(ValueError):
                vrx.location(bad)
        seen = set()
        for label in research.SELECTIONS:
            groups, _ = research.groups(label)
            for group in groups:
                self.assertNotIn(group["path"], seen)
                seen.add(group["path"])

    def test_html_escapes_history(self):
        rows = [["</script><img>", "中文", "a&b"]]
        data = index.json_for_page(rows)
        self.assertNotIn("<", data)
        self.assertEqual(json.loads(data), rows)
        with tempfile.TemporaryDirectory(dir=ROOT) as root:
            page = Path(root) / "index.html"
            with patch.object(index, "PAGE", page), patch.object(index, "LOCAL", Path(root)):
                index.render(rows)
                index.render(rows)
                self.assertIn(data, page.read_text("utf-8"))
                page.write_text("manual")
                with self.assertRaises(ValueError):
                    index.render(rows)

    @unittest.skipUnless((ROOT / "toolchain/local/python-ext4").is_dir(), "Local ext4 module unavailable")
    def test_extents(self):
        import extract_factory_tree as tree

        source = io.BytesIO(b"xxxxABCD12345678")
        spans = [SimpleNamespace(ee_block=1, ee_start=1, len=1, is_initialized=True),
                 SimpleNamespace(ee_block=2, ee_start=2, len=1, is_initialized=False),
                 SimpleNamespace(ee_block=3, ee_start=3, len=1, is_initialized=True)]
        node = SimpleNamespace(i_size=14, has_extents=True, extents=spans, block_size=4, volume=source)
        self.assertEqual(b"".join(tree.file_blocks(node, 16)), b"\0"*4 + b"ABCD" + b"\0"*4 + b"56")
        spans[2].ee_block = 2
        with self.assertRaises(ValueError):
            list(tree.file_blocks(node, 16))


if __name__ == "__main__":
    unittest.main()
