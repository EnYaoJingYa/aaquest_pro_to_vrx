# Offline IMU packet serializer leaf

This directory contains the historical user-authored IMU wire serializer and timestamp helper with their original bytes preserved. The historical inventory in history/builds-v001-v230.md referenced both source paths. The executable is only a leaf validation artifact: no live sensor, calibration, private data, vendor runtime, historical output, firmware image, headset connection or flash is required. It is not a replacement for the production IMU service and does not rebuild SYSTEM_EXT.

From the project root on Windows, using Python and the already installed Unicorn Python module:

    python -B -s src/system_recovery/imu_packet/test_build.py
    python -B -s src/system_recovery/imu_packet/build.py

The build checks the local SDK inventory and pinned headers, links from reviewed source twice in independent scratch directories, compares both results and executes 31 synthetic contract checks on the real AArch64 instructions. The checks cover field order, monotonic timestamp mapping, invalid values, stale arrival, null pointers and output preservation. No prior executable is input. Missing tools or unexpected bytes fail explicitly.

To save an ELF and JSON receipt only after both builds and the offline fixture pass:

    python -B -s src/system_recovery/imu_packet/build.py --run-name imu-packet-<fresh-suffix>

This writes to one new project directory under out/system_recovery. No other candidate is overwritten. The verified pinned ELF is 5,952 bytes, SHA-256 8567349cd167d151c0ff292366918cc67718f8020f22a2ce79cc3f30db1d6154.
