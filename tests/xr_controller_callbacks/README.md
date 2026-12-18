# XR controller callbacks (host-only)

This standalone test compiles the production `vrx_space_bridge.cpp` and
`vrx_qvr_head.cpp` with synthetic OpenXR callbacks. It verifies:

- All five controller action fields, left/right subaction routing, and original
  activity flags and timestamps.
- Unsupported actions are left inactive and a late callback error clears the
  whole output rather than exposing a partial frame.
- Valid vibration payloads and callback errors are forwarded unchanged.
  Invalid payloads are rejected before the callback runs.

Run from the repository root on Windows with PowerShell 7:

```powershell
pwsh -NoProfile -File tests/xr_controller_callbacks/run.ps1 -SdkRoot '<local SDK directory>'
```

The SDK directory layout matches the existing space-contract host test: Clang
19.1.5 in `msvc2022/VC/Tools/Llvm/x64/bin`, MSVC 14.44.35207, and Windows SDK
10.0.22621.0. The runner uses a fresh temporary directory and prints the test
exit status, executable path and SHA-256. It does not touch the headset or
load any Android runtime. A pass is an offline callback regression result, not
a complete XR library build or evidence that the controls work on a headset.
