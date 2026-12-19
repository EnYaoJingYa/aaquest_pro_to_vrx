# Camera service init declaration source

`build_init_rc.py` is the source representation of
`/etc/init/vrx-meta-camera-service.rc`. The service is intentionally disabled
at late start and is started after boot completion when the one-shot camera
verification service has stopped. The HIDL interface is declared by VINTF, so
the init file does not duplicate an `interface` option.

```powershell
python -I -B src/system-ext/camera_init_rc/build_init_rc.py `
  --output-dir out/source_build/camera-init-rc
python -B -m unittest discover -s src/system-ext/camera_init_rc
```
