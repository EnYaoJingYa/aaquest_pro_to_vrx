# Original IMU link inputs: read-only provenance

From the Windows project root:

    python -B -s src/system_recovery/imu_stock_link_inputs/verify.py

The verifier checks the locked original Quest Pro v74 SYSTEM and SYSTEM_EXT donor images before opening four exact ordinary paths: SYSTEM libfmq.so, libbinder_ndk.so and liblog.so; SYSTEM_EXT vendor.oculus.hardware.sensors@1.0.so. It checks regular-file type, size and SHA-256, then writes a JSON receipt only to stdout. No extracted copies, readback access, firmware output, network or headset access are part of this procedure.

These are pinned stock link dependencies for the IMU build, not a replacement for the deployed adapted library. The exact source closure for the current adapted runtime is not established. This check does not reproduce the runtime, SYSTEM_EXT or device behavior.
