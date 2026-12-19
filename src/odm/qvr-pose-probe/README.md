# ODM QVR pose/camera helper source closure

This directory contains the exact C++ source versions used by the final V153
ODM `/bin/vrx-qvr-pose-probe` member:

- pose probe, QVR head client, tracking session and Meta head broker;
- V141 `vrx_space_bridge.cpp` revision paired with the final bridge/region headers;
- V132 QVR camera backend/header set used by the V153 camera verification path;
- the three OpenXR headers used for that compile, tracked in
  [include/openxr](include/openxr/) under their original license.

The original import path was `openxr-dispatcher-open/vendor/openxr`.
All three files matched that source by SHA-256 before the old checkout was
removed. The build resolves the headers inside this project.

`build_qvr_pose_probe.py` generates the two calibration headers from the pinned
`inputs/blobs/vrx_1154/vrx_persist.img` and compiles the Android API 32 AArch64
ELF. The expected B-slot identity is 682,432 bytes and SHA-256
`0d8099f3a46042f1f602cd518b058a95d62756576c86bab4545e6f8dcde18c70`.

No device access or flashing is performed.
