# Camera profile source

`build_profile.py` is the source form of the SYSTEM_EXT_B
`/etc/vrx-meta-camera.profile` asset. It encodes the reviewed VRX FromFile
calibration route, QVR channel choice, and four native orientation codes.

```powershell
python -I -B src/system-ext/camera_profile/build_profile.py `
  --output-dir out/source_build/camera-profile
python -B -m unittest discover -s src/system-ext/camera_profile
```

The builder writes only below the ignored `out/` directory and refuses to
overwrite an existing file. The output is a build product and is not tracked.
