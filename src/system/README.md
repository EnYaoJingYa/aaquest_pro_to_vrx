# VRX space bridge: isolated host fixture

This directory keeps the bridge sources for stage/controller coordinate
transforms, QVR head snapshots and head-packet publication. Calibration is
passed in by the caller. The included fixture uses only invented host data;
it does not read any firmware, device settings or historical test data.

## Host-only check (Windows)

From the project root, using PowerShell 7:

```powershell
pwsh -NoProfile -File ./src/system/build-host-synthetic-test.ps1 -SdkRoot '<local SDK directory>'
```

The SDK directory supplies Clang 19.1.5 (VS LLVM x64), MSVC 14.44.35207
and Windows SDK 10.0.22621.0. These tools are local prerequisites; the
script does not install them. The build explicitly compiles the two
production translation units plus the synthetic fixture, with warnings as
errors and assertions enabled. The executable and intermediates go in a
new directory under `out/system/`, and the script reports its exit status
and SHA-256.

The fixture checks right-handed coordinate changes, bounds/pose validity,
controller freshness and generation matching, generic head calibration
math, clock underflow/overflow, and packet publication/invalidation through
an in-memory buffer. Neither the historical host runner nor its fixture is
part of this check. The vendored Khronos OpenXR 1.1.54 API headers and their
licenses are in `include/openxr/`.

This is an isolated host check. It does **not** exercise a headset, boot a
ROM, prove compatibility with the running tracking service, or claim that
the bridge is integrated into any V365 image.
