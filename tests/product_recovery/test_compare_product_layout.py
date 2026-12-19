"""Synthetic-only tests for the bounded read-only PRODUCT comparator."""
import io
from pathlib import Path
import struct
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare_product_layout import LogicalView, metadata_regions, compare_streams


def image():
    data = bytearray(65536)
    for offset, value in ((0,8),(4,64),(20,1),(24,0),(32,64),(40,8),(96,2)):
        struct.pack_into('<I',data,1024+offset,value)
    struct.pack_into('<H',data,1024+56,0xEF53)
    struct.pack_into('<H',data,1024+88,128)
    struct.pack_into('<III',data,2048,3,4,5)
    return data


class ViewTests(unittest.TestCase):
    def test_linear_and_zero(self):
        backing=io.BytesIO(b'ABCDxyz')
        view=LogicalView(backing,[{'logical_offset_bytes':0,'bytes':4,'type':'linear','physical_offset_bytes':0},
                                  {'logical_offset_bytes':4,'bytes':3,'type':'zero'},
                                  {'logical_offset_bytes':7,'bytes':3,'type':'linear','physical_offset_bytes':4}])
        self.assertEqual(view.read(),b'ABCD\0\0\0xyz')
        view.seek(2); self.assertEqual(view.read(6),b'CD\0\0\0x')
        self.assertEqual(view.seek(-3,2),7)
        self.assertEqual(view.read(99),b'xyz')
    def test_reject_hole(self):
        with self.assertRaises(ValueError):
            LogicalView(io.BytesIO(),[{'logical_offset_bytes':1,'bytes':4,'type':'zero'}])
    def test_reject_type(self):
        with self.assertRaises(ValueError):
            LogicalView(io.BytesIO(),[{'logical_offset_bytes':0,'bytes':4,'type':'cow'}])
    def test_reject_short_read(self):
        view=LogicalView(io.BytesIO(b'x'),[{'logical_offset_bytes':0,'bytes':4,'type':'linear','physical_offset_bytes':0}])
        with self.assertRaises(ValueError): view.read()
    def test_reject_outside_seek(self):
        view=LogicalView(io.BytesIO(),[{'logical_offset_bytes':0,'bytes':4,'type':'zero'}])
        with self.assertRaises(ValueError): view.seek(-1)
        with self.assertRaises(ValueError): view.seek(5)


class MetadataTests(unittest.TestCase):
    def test_geometry_and_complete_equal(self):
        data=image(); geo,regions=metadata_regions(io.BytesIO(data),len(data))
        result=compare_streams(io.BytesIO(data),io.BytesIO(data),len(data),regions)
        self.assertEqual(geo['block_bytes'],1024)
        self.assertEqual(result['differing_bytes'],0)
        self.assertTrue(result['bytes_equal'])
        self.assertEqual(sum(r['covered_bytes'] for r in result['regions'].values()),len(data))
    def test_difference_categories(self):
        data=image(); other=bytearray(data)
        for offset in (1030,2050,3073,4097,5121,8000): other[offset]^=1
        _,regions=metadata_regions(io.BytesIO(data),len(data))
        result=compare_streams(io.BytesIO(data),io.BytesIO(other),len(data),regions)
        self.assertEqual(result['differing_bytes'],6)
        for label in ('primary_superblock','primary_group_descriptors','block_bitmap','inode_bitmap','inode_table','unclassified_filesystem_bytes'):
            self.assertEqual(result['regions'][label]['differing_bytes'],1)
    def test_tail(self):
        data=image()+bytearray(128); other=bytearray(data); other[-1]=1
        _,regions=metadata_regions(io.BytesIO(data),len(data))
        result=compare_streams(io.BytesIO(data),io.BytesIO(other),len(data),regions)
        self.assertEqual(result['regions']['image_tail']['differing_bytes'],1)
    def test_bad_magic(self):
        data=image(); data[1080]=0
        with self.assertRaises(ValueError): metadata_regions(io.BytesIO(data),len(data))
    def test_unsupported_meta_bg(self):
        data=image(); struct.pack_into('<I',data,1120,0x12)
        with self.assertRaises(ValueError): metadata_regions(io.BytesIO(data),len(data))
    def test_reject_overlap(self):
        data=image(); struct.pack_into('<I',data,2048,2)
        with self.assertRaises(ValueError): metadata_regions(io.BytesIO(data),len(data))
    def test_reject_uncovered_tail(self):
        with self.assertRaises(ValueError): compare_streams(io.BytesIO(b'xx'),io.BytesIO(b'xx'),2,[(0,1,'subset')])
    def test_reject_short_comparison(self):
        with self.assertRaises(ValueError): compare_streams(io.BytesIO(b'x'),io.BytesIO(b'xx'),2,[(0,2,'all')])


if __name__ == '__main__': unittest.main()
