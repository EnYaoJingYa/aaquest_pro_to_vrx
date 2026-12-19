# V238-derived IMU startup component

Build the one ordinary startup declaration, not an image, from the pinned local template:

    python -I -B src/system_recovery/imu_service_rc_v238/build_service_rc.py --run-id imu-rc-first

The source template was rendered offline from the static historical IMU_INIT_RC declaration,
without importing or running the legacy build. The V238 assembly lists this path as changed;
V239 verifies that same template before preserving it, and V240 inherits it. The known
B-base identity is 461 bytes; the donor has no such member. Only the template is a build input,
not the readback, historical images, trust configuration or device state.
