# ODM SSC IMU temperature service

This directory contains the V181 ODM service source
`vrx_ssc_imu_temperature.cpp`, its shared sample header, and the SELinux
fragment used by the final ODM. The V1 AIDL definitions are shared with the
SYSTEM_EXT IMU component under `src/system_recovery/imu_v336/aidl/`.

`build_ssc_imu_temperature.py` regenerates the AIDL NDK stubs from the pinned
SDK Build Tools, links against locked VRX/Q/VNDK inputs and produces the exact
77,208-byte executable with SHA-256
`0c8fc80dd78afa019e9622c569273136082d726d33a2c31757f38c16aa414592`.
The compile maps the generated AIDL staging path to the historical build path
string with `-ffile-prefix-map`, because that string is embedded in `.rodata`.

No device access or flashing is performed.
