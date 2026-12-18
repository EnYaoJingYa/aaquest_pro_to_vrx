# Pure IMU startup-rate offline contract

From the Windows project root:

    python -B -s src/system_recovery/imu_startup_rate/test_startup_rate.py

The historical source header is pinned to the same raw SHA-256 in both approved IMU build receipts. Both historical IMU libraries and the exact current B-base IMU library define the ordinary StartupRate::ReadyWith symbol in the ELF static symbol table. This ties the interface and source lineage to the real component; it does not establish that the whole runtime library was built from this checkout.

The test links the original header with an isolated harness twice using the pinned local Android ARM64 toolchain, and executes 15 synthetic checks. Checks cover startup window, timestamp ordering, plausible period and inter-sensor skew boundaries, replacing stale history, and a rejected invalid count. The winning ELF exists only in temporary scratch. No live sensor, firmware input, old outputs, readback, device authorization or calibration is used by the test. This is not a native service or SYSTEM_EXT build.
