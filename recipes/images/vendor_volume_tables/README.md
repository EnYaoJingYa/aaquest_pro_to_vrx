# Preserved VENDOR audio volume tables

This single-file recipe extracts the unchanged original VRX 1154
`/etc/default_volume_tables.xml`, an ordinary declarative audio resource
referenced by the factory `audio_policy_configuration.xml` through XInclude.
It is distinct from the nine prior multimedia files and 59 stock inventory
files. The V365 manifest lists a V208-derived VENDOR image; neither historical
release image is used. The build only accepts the project-local original
\`inputs/blobs/vrx_1154/vrx_vendor_b.img\` (874,868,736 bytes; SHA-256
\`684cd97770f27bc12431c3b150b19b6ba1f42f5ef12502cdd8e875c7593b902b\`).
The toolchain is pinned and \`e2fsck -fn\` must pass. The source is hashed again
before reading the named XML. No external super or manual-readback fallback.

From the repository root on Windows with Python 3.10+:

```powershell
$run = Join-Path $env:TEMP ('vrx-vendor-volume-tables-' + [guid]::NewGuid().ToString('N'))
python -I -B recipes/images/vendor_volume_tables/volume_tables.py build --run-dir $run
python -I -B recipes/images/vendor_volume_tables/volume_tables.py verify --run-dir $run
```

The separate verifier checks the 5,133 bytes against the same named XML in the
manual B-base readback and expects file mode 0644. SHA-256:
`74351f4549f191db2c51e3e05e74240d28817068147cfc3f0ef69bd933a6f951`.

The full original-input digest is checked, but there is no whole-partition
readback comparison, extended attributes, device state or runtime verification. The output is a standalone XML
file, not a complete or flashable VENDOR image.
