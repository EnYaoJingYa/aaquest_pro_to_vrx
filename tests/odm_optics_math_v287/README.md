# Historical V287 optics math: host-only regression

This folder isolates the historical pure field-of-view angle conversion and
mesh serialization math. The V287 ODM build manifest separately pins
`build_vrx_quest_mesh.py` to
`52bfcdf40ce6f021808645e45b40fb80f5b30c6165b0076c7ee2b464ea630eca`.
The surviving original source matches that digest. The isolated file keeps
only `MESH_MAGIC`, `HEADER`, `VERTEX`, `MeshDisplay`, `fov_degrees` and
`encode_quest_mesh` from it, with standard-library imports and local type aliases.

Run on the host from the repository root:

```powershell
python -I -B tests/odm_optics_math_v287/test_optics_math.py
```

The fixtures use only a made-up 2x2 geometry in memory. They save no
calibration, mesh, native library or image files. Same synthetic input produces
the same bytes even with reversed dictionary order. These tests check numeric
and formatting behavior only: they do not establish panel optics, physical
calibration, firmware equivalence or headset behavior. This is not a source or
build recipe for either `libvrapiimpl.so` or `libvrruntimeservice.so`.
