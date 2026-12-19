"""Fast, in-memory tests. No sibling history or ext4 installation required."""

import copy
import hashlib
import importlib.util
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

FILE = Path(__file__).resolve().parents[1] / "tools/audit_system_ext_lineage.py"
SPEC = importlib.util.spec_from_file_location("audit_system_ext_lineage", FILE)
audit = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = audit
SPEC.loader.exec_module(audit)

INSTALL = b"""rm /etc/a
cd /etc
write source_0 a
set_inode_field /etc/a uid 0
set_inode_field /etc/a gid 2000
set_inode_field /etc/a mode 0100755
ea_set -f source_0.security.selinux /etc/a security.selinux
rmdir /empty
"""


class ScriptTests(unittest.TestCase):
    def test_lf_preserves_trailing_newline_and_command_order(self):
        data = audit.lf(INSTALL.replace(b"\n", b"\r\n"))
        self.assertEqual(data, INSTALL)
        self.assertNotEqual(audit.lf(data.rstrip()), INSTALL)
        self.assertEqual(audit.commands(37, data), [
            audit.Event(37, "-", "/etc/a"),
            audit.Event(37, "write", "/etc/a", 2000, "0o100755"),
            audit.Event(37, "r", "/empty"),
        ])

    def test_reject_unknown_incomplete_and_misdirected_commands(self):
        for data in (b"dump /a /b\n", b"cd /etc\n", b"rm /../etc\n", b"",
                     INSTALL.replace(b"/etc/a gid", b"/etc/b gid"),
                     INSTALL.replace(b"source_0.security", b"other.security"),
                     INSTALL.replace(b"uid 0", b"uid 1")):
            with self.subTest(data=data), self.assertRaises(ValueError):
                audit.commands(1, data)

    def test_mkdir(self):
        data = b"""mkdir /overlay
set_inode_field /overlay uid 0
set_inode_field /overlay gid 0
set_inode_field /overlay mode 040755
ea_set -f overlay.security.selinux /overlay security.selinux
"""
        self.assertEqual(audit.commands(1, data), [audit.Event(1, "d", "/overlay", 0, "0o40755")])

    def test_nested_partition_and_assembly_precedence(self):
        record = dict(partition="system_ext_b", image="system_ext.img", bytes=audit.SIZE,
                      sha256="f"*64, previous_image="rollback\\system_ext.img", previous_sha256="a"*64)
        nested = {"partitions": {"system": {}, "system_ext": record}}
        self.assertIs(audit.system_ext_record(nested, "23"), record)
        self.assertEqual(audit.predecessor(record), ("rollback", "a"*64))
        record.update(assembly_parent_build="base/build.json", assembly_parent_sha256="b"*64)
        self.assertEqual(audit.predecessor(record), ("base", "b"*64))
        record["assembly_parent_sha256"] = ""
        with self.assertRaises(ValueError):
            audit.predecessor(record)
        record["partition"] = "system_ext_a"
        with self.assertRaises(ValueError):
            audit.system_ext_record(nested, "23")

    def test_walk_includes_rollbacks_only_as_evidence(self):
        names = {i: f"probe_usb_vrx_test_{i}" for i in range(149)}
        names.update({0: audit.V4, 1: audit.XRCB, 4: audit.FEATURES,
                      5: "probe_usb_vrx_powerstate_sensor_socket",
                      6: "probe_usb_vrx_powerstate_tracking_mount", 148: audit.END})
        pin = {i: f"{i:064x}" for i in names}
        pin.update({0: audit.BASE, 4: audit.FEATURES_SHA, 148: audit.TARGET})
        records = {names[i]: dict(sha256=pin[i], previous_sha256=pin[i-1],
                                  previous_image=names[i-1] + "/system_ext.img") for i in range(1, 149)}
        records[audit.V4] = dict(sha256=audit.BASE)
        files = {}

        def script(directory, file):
            files[directory.name] = file
            return SimpleNamespace(read_bytes=lambda: b"rm /x\r\n")

        def receipt(root, name):
            return Path(name), records[name]

        with patch.multiple(audit, SCRIPTS={}, receipt=receipt, evidence=script):
            stages = audit.history(Path("."))
            self.assertEqual(sorted(stages), [1, 2, 3, 4, *range(7, 149)])
            self.assertEqual({n for n, f in files.items() if f == "debugfs.txt"}, {names[37], names[38]})
            self.assertEqual(stages[7].commands, hashlib.sha256(b"rm /x\n").hexdigest())
            self.assertEqual(stages[7].record["previous_sha256"], pin[6])
            links = audit.report({"history": [], "members": {}, "inplace": {}}, stages, True)["history"]
            self.assertEqual({r["step"]: r["copy_parent"] for r in links
                              if r["copy_parent"] != r["receipt_parent"]},
                             {3: names[1], 4: names[1], 7: names[4]})
            records[names[89]]["previous_sha256"] = "e"*64
            with self.assertRaisesRegex(ValueError, "step 88"):
                audit.history(Path("."))


class PlanTests(unittest.TestCase):
    def setUp(self):
        steps = (1, 2, 3, 4, 7, 84, 147, 148)
        overrides = patch.multiple(audit, STEPS=steps, IN_PLACE={7: {"/keep", "/stock"}},
                                   RESIDUALS={(84, "/a"): 1})
        overrides.start()
        self.addCleanup(overrides.stop)
        self.stages = {}
        rows = []
        for step, ops, files in (
            (1, ["+/keep"], {"/keep": "1"}),
            (2, ["~/branch"], {"/branch": "2"}),
            (3, ["~/branch"], {"/branch": "3"}),
            (4, ["~/a"], {"/a": "4"}),
            (7, ["-/a"], {"/keep": "5", "/stock": "6"}),
            (84, ["V289/a"], {"/a": "7"}),
            (147, ["-/a", "~/a"], {"/a": "8"}),
            (148, ["-/a", "+/a"], {"/a": "9"}),
        ):
            name = "offline_vrx_test_v289" if step == 84 else f"stage_{step}"
            sha = f"{step:064x}"
            rows.append(dict(step=step, name=name, image=sha, commands="c"*64, operations=ops))
            events = []
            for op in ops:
                path = op[op.index("/"):]
                events.append(audit.Event(step, "-", path) if op.startswith("-") else
                              audit.Event(step, "write", path, 0, "0o100644"))
            record = dict(sha256=sha, files={p: h*64 for p, h in files.items()})
            self.stages[step] = audit.Stage(Path(name), record, "c"*64, events)
        members = {}
        for key, n, sha in (("/keep", 10, "5"), ("V289", 11, "7"), ("/a", 11, "9")):
            members[key] = dict(mtime=123, gid=0, mode="0o100644", inode=n, label="system_file",
                                runs=[[n, 1]], sha256=sha*64)
        self.lock = dict(schema=1, base=audit.BASE, first_image=84, second_image=147, last_time=1797529021,
                         last_kbytes=234265, lib64_expand=326062, inplace={"/stock": "6"*64},
                         history=rows, members=members)

    def test_copy_source_inplace_and_reused_inode(self):
        saved, members = audit.audit(self.lock, self.stages)
        self.assertEqual(set(saved[84][0]), {"/keep", "/a"})
        self.assertEqual(saved[84][1]["/keep"], "5"*64)
        self.assertEqual(members["V289"].step, 84)
        self.assertEqual(members["/a"].step, 148)

    def test_reject_stage_drift(self):
        for key, bad in (("step", 5), ("name", "other"), ("image", "d"*64), ("commands", "f"*64),
                         ("operations", ["+/a", "-/a"]), ("operations", ["-/a", "~/a"])):
            lock = copy.deepcopy(self.lock)
            lock["history"][-1][key] = bad
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "step 148"):
                audit.audit(lock, self.stages)

    def test_reject_wrong_version_and_missing_or_stale_members(self):
        for mutate in (lambda x: x["history"][-3].update(operations=["V288/a"]),
                       lambda x: x["members"].pop("V289"),
                       lambda x: x["members"]["V289"].update(sha256="9"*64),
                       lambda x: x["members"]["/keep"].update(sha256="1"*64),
                       lambda x: x["inplace"].clear(),
                       lambda x: x["members"]["/a"].update(runs=[[10, 1]])):
            lock = copy.deepcopy(self.lock)
            mutate(lock)
            with self.assertRaises(ValueError):
                audit.audit(lock, self.stages)

    def test_reject_payloads_and_wrong_types(self):
        for mutate in (lambda x: x.update(data="AAEC"), lambda x: x.update(schema=True),
                       lambda x: x["history"][0].update(blob=[1, 2]),
                       lambda x: x["members"]["/a"].update(raw="00ff"),
                       lambda x: x["members"]["/a"].update(runs=[[1, 2, 3]]),
                       lambda x: x["members"]["/a"].update(runs=[[True, 1]]),
                       lambda x: x["members"]["/a"].update(runs=[[audit.BLOCKS, 1]]),
                       lambda x: x["members"]["/a"].update(label="A"*4096)):
            lock = copy.deepcopy(self.lock)
            mutate(lock)
            with self.assertRaises(ValueError):
                audit.audit(lock, self.stages)
        with self.assertRaises(ValueError):
            json.loads('{"history": [], "history": []}', object_pairs_hook=audit.unique)


class PhysicalTests(unittest.TestCase):
    def test_bitmap_and_residue(self):
        sb = SimpleNamespace(s_blocks_count_lo=audit.BLOCKS, s_first_data_block=0, s_blocks_per_group=8)
        image = Mock(block_size=4096, superblock=sb, group_descriptors=[SimpleNamespace(bg_block_bitmap=1)])
        image.block_read.return_value = b"\xfb"
        bitmap = audit.Allocation(image)
        event = audit.Event(29, "write", "/etc/init/vrx-controller-scaffold.rc")
        old = Mock()
        old.block_read.return_value = b"\xfb"
        args = (old, image, bitmap.free, event, [[1, 2]], [])
        self.assertEqual(audit.check_residue(*args), (1, 0))
        old.block_read.return_value = b"changed"
        with self.assertRaisesRegex(ValueError, "free block 2"):
            audit.check_residue(*args)
        with self.assertRaisesRegex(ValueError, "residual data"):
            audit.check_residue(old, image, bitmap.free, audit.Event(37, "write", "/temp"), [[2, 1]], [])

    def test_index_after_data_and_mtime(self):
        node = SimpleNamespace(has_extents=True, i_mode=SimpleNamespace(value=0o100644),
                               i_no=11, i_uid=0, i_gid=0, i_mtime=7,
                               xattrs=[("security.selinux", b"u:object_r:test:s0\0")],
                               osd2=SimpleNamespace(linux2=SimpleNamespace(l_i_uid_high=0, l_i_gid_high=0)),
                               extents=[SimpleNamespace(ee_start=5, ee_len=4, is_initialized=True)],
                               indices=[SimpleNamespace(ei_leaf=3)])
        self.assertEqual(audit.physical_runs(node), ([[5, 4]], [[3, 1]]))
        m = dict(mode="0o100644", gid=0, inode=11, mtime=7, label="test")
        audit.check_inode(node, m, "/a")
        node.i_mtime = 8
        with self.assertRaisesRegex(ValueError, "mtime"):
            audit.check_inode(node, m, "/a")

    def test_stream_digest(self):
        data = b"x" * ((1 << 20) + 1)
        self.assertEqual(audit.stream_sha(io.BytesIO(data)), hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    unittest.main()
