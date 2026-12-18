"""Synthetic guards for the offline-only vendor comparison."""
import io
import unittest

from vendor_recovery_delta import BoundedReader, compare


class BoundedReaderTests(unittest.TestCase):
    def test_only_reviewed_window(self):
        source = io.BytesIO(b"private" + b"ABCD" + b"private")
        reader = io.BufferedReader(BoundedReader(source, 7, 4))
        self.assertEqual(reader.read(), b"ABCD")
        self.assertEqual(reader.read(), b"")

    def test_seek_bounds(self):
        reader = BoundedReader(io.BytesIO(b"1234567"), 2, 3)
        for offset in (-1, 4):
            with self.assertRaises(ValueError):
                reader.seek(offset)
        with self.assertRaises(ValueError):
            reader.seek(0, 3)
        self.assertEqual(reader.seek(-1, 2), 2)
        self.assertEqual(reader.read(1), b"5")

    def test_short_file_rejected(self):
        reader = BoundedReader(io.BytesIO(b"123"), 2, 3)
        with self.assertRaises(ValueError):
            reader.read(3)

    def test_negative_range_rejected(self):
        for start, size in ((-1, 1), (0, -1)):
            with self.assertRaises(ValueError):
                BoundedReader(io.BytesIO(b"abc"), start, size)

    def test_seek_repositions(self):
        reader = io.BufferedReader(BoundedReader(io.BytesIO(b"ABCDEF"), 1, 4))
        self.assertEqual(reader.read(2), b"BC")
        self.assertEqual(reader.seek(1), 1)
        self.assertEqual(reader.read(), b"CDE")


class ComparisonTests(unittest.TestCase):
    def row(self, digest="a", scope="ordinary_file_hashed", size=3):
        row = {"type": "File", "bytes": size, "inode": 1, "mode": 33188,
               "uid": 0, "gid": 0, "content_scope": scope}
        if digest is not None:
            row["sha256"] = digest
        return row

    def test_equal_regular_hash(self):
        result = compare({"/lib/x.so": self.row()}, {"/lib/x.so": self.row()})
        self.assertEqual(result["equal_hashed_regular_file_count"], 1)

    def test_equal_size_but_changed_content(self):
        result = compare({"/lib/x.so": self.row()}, {"/lib/x.so": self.row("b")})
        self.assertIn("/lib/x.so", result["changed_regular_files"])
        self.assertEqual(result["metadata_changes"], {})

    def test_excluded_not_false_pass(self):
        row = self.row(None, "excluded_sensitive_or_policy")
        result = compare({"/etc/calibration": row}, {"/etc/calibration": row})
        self.assertEqual(result["equal_hashed_regular_file_count"], 0)
        self.assertEqual(result["excluded_content_paths"], ["/etc/calibration"])

    def test_added_and_removed(self):
        result = compare({"/old": self.row()}, {"/new": self.row()})
        self.assertEqual(result["added"], ["/new"])
        self.assertEqual(result["removed"], ["/old"])

    def test_metadata_difference_not_ignored(self):
        result = compare({"/lib/x.so": self.row()}, {"/lib/x.so": self.row(size=4)})
        self.assertEqual(result["metadata_changes"]["/lib/x.so"]["bytes"], [3, 4])


if __name__ == "__main__":
    unittest.main()