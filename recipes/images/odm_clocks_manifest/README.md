# ODM clocks manifest: one data-only file

Generates the ordinary VINTF clock-interface declaration as a single 224-byte
ASCII XML file. It neither registers/starts a service nor modifies clock,
thermal, boot or security settings.

## Provenance and scope

The three values and layout come from the `VINTF` literal in the historical
`rom_v74_vrx/build_vrx_clocks_hal.py` (SHA-256
`39d6057bf183413a3a39d10eeb9230f4966f60f33747e5892a806cdb0bd8ecf2`).
Only the literal was inspected; that script is not executed or imported by
this recipe. The rendition is pinned to SHA-256
`ab4af4376b0a5d0235da8acb3725bf0375edc7b4c00686305a15646f702e495a`.
The standalone builder takes no firmware, build, or readback artifacts as
inputs.

On Windows with Python 3.10+, from the repository root:

```powershell
$run = Join-Path $env:TEMP ('vrx-clocks-xml-' + [guid]::NewGuid().ToString('N'))
python -I -B recipes/images/odm_clocks_manifest/manifest.py build --run-dir $run
python -I -B recipes/images/odm_clocks_manifest/manifest.py verify --run-dir $run
```

The builder refuses to reuse an existing run directory. The independent
verifier reads the current approved manual B-base and pinned 1154 factory
B-base with the repository's bounded super metadata/ext4 readers. It only
opens the named `/etc/vintf/manifest.xml` inside each `odm_b`: the manual
copy must be byte-identical with mode 0644, and the same path must be absent
in the factory image. It prints a JSON result and never extracts the target
file. This is an offline file-level check, not a complete ODM build, a
merged runtime check or hardware evidence.
