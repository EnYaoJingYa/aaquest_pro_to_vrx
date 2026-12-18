# Pure stereo exposure request validation

The exact original function and numeric scaling constant come from
`offline_vrx_camera_backend_v365_20261218_build2/sources/vrx_meta_camera_platform.cpp`.
The typed request declarations are exact byte slices from the pinned recovered
headers. This isolated leaf normalizes caller-supplied numbers and rejects
malformed or incompatible stereo values without changing the output.
It never opens a camera, sends controls, or uses calibration.

Run from the repository root on Windows:

    python -B src/system_recovery/camera_exposure/build_exposure_leaf.py --run-id exposure-leaf-1

Add `--sdk-root` for the project’s pinned Windows host test toolchain to run
synthetic success and rejection tests. Fresh AArch64 objects and a receipt are
written under `out/system_recovery/camera_exposure/`.

A read-only, SHA-verified inspection of the manual SYSTEM_EXT B base found the
same internal function name in the already-reviewed camera backend ELF. The
observation is recorded in the lock file; the backend is not a build input.
The local object does not establish binary-body identity in that ELF, service
activation, live camera behavior, or completeness of the ROM.
