# V336 IMU service (standalone)

Rebuilds `/bin/vrx-meta-imu-service` as a separate Android ARM64 executable. It does not modify the existing IMU shared-library recipe, assemble SYSTEM_EXT, or access a device or readback.

From the project root, choose an unused run ID:

```powershell
python -B src/system_recovery/imu_v336_service/build.py --sdk-root (Resolve-Path .\toolchain\local\android-sdk).Path --run-id service-local-001
```

The entry checks the ordinary service source against its V336 source pin, reuses the canonical SDK/stock-input pins, and rebuilds `libvrx_meta_imu.so` before linking the executable. Historical binaries are references, not build inputs.

- Source SHA-256: `1f5a66cf20ab38145e38d2b3995b5e272ce03467d111228b92a041ced6cfe621`.
- Required freshly compiled IMU library SHA-256: `5180d863e5063a88a7d93bc301ef02a4534c3b9663358431295bc801abda13ff`.
- V336 service target: **85,904 bytes**, SHA-256 `1090b1a2a66a2dc4d01942fa7d077137898457e08b753e6da53f2102ea737314`.
- The historical V336 compile receipt (#35331–35334) and installed-path assembly record (#37675–37678) identify this target.
- Verified isolated run: [`service-result.json`](../../../out/system_recovery/imu_v336/service-verify-20261219-a6c1/service-result.json). The persisted entry uses that run's ordinary source, flags and pins. It writes a new artifact and receipt under `out/system_recovery/imu_v336/<run-id>/`.

The build receipt establishes a byte match to the **historical V336 service executable**; the build did not read the reference image. A separate read-only check of the December 18 manual SYSTEM_EXT B readback confirmed the same single installed file: `/bin/vrx-meta-imu-service`, **85,904 bytes**, mode **0755**, owner/group **0:0**, SHA-256 **1090b1a2a66a2dc4d01942fa7d077137898457e08b753e6da53f2102ea737314**. This verifies this file only. The service was not executed, the headset was not changed, and no complete or flashable image was produced.
