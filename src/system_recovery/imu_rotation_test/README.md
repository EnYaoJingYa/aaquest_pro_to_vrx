# IMU rotation arithmetic fixture

The original V336 `ProperRotation` and `Rotate` code is pinned as exact
source excerpts. It uses no device, camera, IMU feed, calibration, service,
firmware image, previous output, or historical path at runtime.
The target object and host fixture are test-only.

From the repository root on Windows:

    python -B src/system_recovery/imu_rotation_test/run_rotation_test.py --run-id imu-rotation-1 --sdk-root PATH_TO_PINNED_WINDOWS_SDK

The command checks the source bytes, stages verified public Android headers,
builds two independent AArch64 objects, and runs the Windows fixture with
synthetic input. It accepts a valid 90-degree rotation, rejects reflection,
shear, scaling, and NaN, and verifies isolated overflow on conversion.
Only a fresh subdirectory of `out/system_recovery/imu_rotation_test/` is written.

The V336 IMU library named in its original manifest was separately found
byte-for-byte in the manual SYSTEM_EXT B base. That evidence identifies the
finished file only. This test does not claim that its isolated machine code
matches the linked library, nor that the full library or ROM is reconstructed.
