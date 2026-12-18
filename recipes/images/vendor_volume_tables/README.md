# Preserved VENDOR audio volume tables

This single-file recipe extracts the unchanged original VRX 1154
`/etc/default_volume_tables.xml`, an ordinary declarative audio resource
referenced by the factory `audio_policy_configuration.xml` through XInclude.
It is distinct from the nine prior multimedia files and 59 stock inventory
files. The V365 manifest lists a V208-derived VENDOR image; neither historical
release image is used. The build reads only the original 1154 VENDOR_B extent
and named XML, pinning source table layout and the exact resource hash.

From the repository root on Windows with Python 3.10+:

```powershell
$run = Join-Path $env:TEMP ('vrx-vendor-volume-tables-' + [guid]::NewGuid().ToString('N'))
python -I -B recipes/images/vendor_volume_tables/volume_tables.py build --run-dir $run
python -I -B recipes/images/vendor_volume_tables/volume_tables.py verify --run-dir $run
```

The separate verifier checks the 5,133 bytes against the same named XML in the
manual B-base readback and expects file mode 0644. SHA-256:
`74351f4549f191db2c51e3e05e74240d28817068147cfc3f0ef69bd933a6f951`.

No whole-partition digest, extended attributes, unrelated data, device state
or runtime behavior is verified by this recipe. The output is a standalone XML
file, not a complete or flashable VENDOR image.
