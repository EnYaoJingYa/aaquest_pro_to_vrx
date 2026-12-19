# SYSTEM_EXT framework VINTF source

`build_vintf.py` is the declarative source of the 739-byte
`/etc/vintf/manifest.xml` used by the B-slot provider stack:

- VNDK 32 and 30;
- power-state Java HAL;
- device-certificate HAL;
- controller-provider, IMU, camera-provider, and IAD instances in the
  `vendor.oculus.hardware.sensors` HIDL family.

```powershell
python -I -B src/system-ext/system_ext_vintf/build_vintf.py `
  --output-dir out/source_build/system-ext-vintf
python -B -m unittest discover -s src/system-ext/system_ext_vintf
```

The XML is emitted only under the ignored `out/` tree.
