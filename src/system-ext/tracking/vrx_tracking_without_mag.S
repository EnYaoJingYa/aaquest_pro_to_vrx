.text

// v74 trackingservice: the magnetometer owner at sp+0x348 was already reset.
// Initialize the final scalar of the local MotionSensorProperties object.
    str wzr, [sp, #0x420]
    nop

// Initialize the rest of the object for the existing copy and cleanup code.
    add x8, sp, #0x3c0
    movi v0.16b, #0
    stp q0, q0, [x8]
    stp q0, q0, [x8, #32]
    stp q0, q0, [x8, #64]

// DeviceCapabilities takes an optional magnetometer configuration.
    strb wzr, [sp, #0x568]
