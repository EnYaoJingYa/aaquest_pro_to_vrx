# PRODUCT read-only recovery comparator

This tool compares the bounded PRODUCT recipe output directly with the owner's
manual readback, and compares the pinned untouched donor PRODUCT with that same
reference. The readback is used only for verification. No image is extracted,
patched, rewritten, or used as a build input. No device is contacted.

Run from the project root, using the actual installed Python executable:

```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe" -I -B tests/product_recovery_20261218/test_compare_product_layout.py
& "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe" -I -B tests/product_recovery_20261218/compare_product_layout.py --reviewed-b-table-sha256 b2f19c047c4154dcd116553a39cb38d5650361fddaa9ec68049785620883fbbb
```

The default candidate is `out/product/deterministic_run1/product.candidate.img`.
Use `--candidate` with another regular project output under `out/product/` or
`out/independent_build/` when testing a new build. Parent links, traversal, changed
inputs, an unreviewed B table, incomplete logical extents, overlap with other
partitions, and unexpected geometry fail closed. The fixed input path and
reviewed table digest are project-specific, not generic firmware defaults.

Exit 0 means the compared PRODUCT base bytes are equal, 1 means different, and
2 means a rejected or invalid measurement. None of these results alone accepts a
complete release. The comparison covers the regular PRODUCT B base mapping, not
snapshot/COW merged runtime contents, the A slot, or other physical partitions.

All 339,931,136 bytes are compared. Classifications include the primary ext4
superblock, primary group descriptors, block/inode bitmaps, inode tables and image
tail. The remaining bytes deliberately stay `unclassified_filesystem_bytes`;
this includes data and potentially other metadata. The tool does not interpret
or reveal property values, read individual secret fields, patch security settings,
or copy timestamps or target bytes into a candidate. It is not an ext4 checksum
validator or a substitute for `e2fsck`.

The 13 synthetic tests exercise the bounded reader, partial/short reads, metadata
range coverage, unsupported layouts and equality/difference counts. A real-run
receipt records stdout, stderr and exit independently. It must not be presented
as proof that the underlying source is complete or the headset functions work.

The stock-only bounded recipe remains unchanged. The target still differs and
this comparator supplies localization, not a reconstructed release.
