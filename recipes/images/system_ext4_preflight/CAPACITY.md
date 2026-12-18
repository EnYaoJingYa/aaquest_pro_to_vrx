# SYSTEM_B two-file capacity check (read-only)

The staged VNDK APEX and Composer XML fit by block accounting if the target
reserves **4,561 blocks by size** outside ext4. The modeled headroom is
**365 blocks (1,495,040 bytes)** before any extra attribute or allocation
overhead. This is not an actual allocation, image build, or integrity result.

## Pinned observations

- Quest Pro v74 original SYSTEM pin: 1,178,271,744 bytes, SHA-256
  9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf.
  The ext4 header and all nine group allocation bitmaps agree: 283,103
  4,096-byte blocks, with 862 free in one final run. File length minus the
  ext4 length leaves 18,681,856 bytes outside ext4; that region was not read.
- The recorded SYSTEM_B partition capacity is 315,216 blocks. This figure is
  a comparison boundary, not a build input. The ordinary staged overlay
  archive is pinned by SHA-256
  33bd00b1837a9f64d330173a8c0ca2efb827c3a54293022fd590034b864102c3.
  The two member headers agree with the manifest: VNDK APEX 114,774,647 bytes
  (28,022 blocks), Composer XML 7,815 bytes (two blocks).
- The stock XML size is 7,641 bytes; the estimate does not reclaim either old
  XML block. The existing one-block APEX directory has 3,296 bytes of
  available record space; adding the new name needs 36 bytes.

## Arithmetic and limit

| Item | 4 KiB blocks |
| --- | ---: |
| Maximum ext4 span with the external reservation: 315,216 minus 4,561 | 310,655 |
| Added blocks plus existing free blocks: 310,655 minus 283,103 plus 862 | 28,414 |
| New group metadata: 21 inode-table, two bitmap, one backup superblock, one descriptor | -25 |
| New VNDK payload | -28,022 |
| Budget both XML blocks as new | -2 |
| Remaining before any additional overhead | **365** |

The resulting ordinary layout has modeled contiguous data runs of 12,671 and
15,718 blocks; an allocator need not use this exact layout. See the [Linux ext4
block-group documentation](https://cdn.kernel.org/doc/html/latest/filesystems/ext4/blockgroup.html)
for metadata accounting.

If the original external region must stay at its **original absolute offset**,
ext4 cannot grow into it. Only the existing 862 free blocks are available,
so this overlay does not fit that case. Reserving an equal byte count at the
target's end does not authorize relocating or modifying the original region.
No protected bytes or extended attribute values were read. The authorized
integrity/package inputs and full SYSTEM construction are still unverified;
this note is not signing, flash, or release approval.
