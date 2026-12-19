# V336 IMU shared library

Standalone, offline component recipe for the SYSTEM_EXT_B file `libvrx_meta_imu.so`. It does not build a partition, install code, or connect to a headset. The SO is not marked deployable.

From the repository root on Windows:

```powershell
python -B src/system_recovery/imu_v336/build.py --sdk-root 'PATH_TO_ANDROID_SDK' --run-id independent-01
```

The SDK must provide Windows NDK `27.3.13750724` and Build Tools `35.0.0`. The command checks the Clang, LLD, and AIDL binary hashes. Without `--sdk-root` it expects the SDK under `inputs/blobs/toolchains/android-sdk`; no automatic tool discovery or download is used.

Project-local fixed inputs: Quest Pro v74 `quest_system.img` and `quest_system_ext.img`, the approved `gsi_vndk_v30.apex`, and `inputs/blobs/toolchains/aosp_vndk31_headers_2df3781.tar.gz`. The latter is the hash-locked AOSP platform header archive. Only the allowlisted ordinary link members and platform header trees are staged. Do not use any of the manually backed-up or prior output images as build inputs.

The seven translation units are listed in order in `source-lock.json`. The last one, `vrx_meta_camera_calibration.cpp`, is the original shared source helper; the compiler reads its source and headers, not a device or a device-specific calibration file. The IMU service executable is outside this component.

The output is `out/system_recovery/imu_v336/<run-id>/libvrx_meta_imu.so` with `result.json`. A run ID cannot be reused. A component pass requires 226,560 bytes and SHA-256 `5180d863e5063a88a7d93bc301ef02a4534c3b9663358431295bc801abda13ff`. Any different size or hash is reported as a mismatch and exits nonzero. The manual B reference is only a previously verified expected digest; it is never opened by the builder.

Fast source/order/containment checks (no toolchain or device):

```powershell
python -B -m unittest discover -s src/system_recovery/imu_v336 -p test_build.py
```
