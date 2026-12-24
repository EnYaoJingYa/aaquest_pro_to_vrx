// Keep the stock IMag path when createMagSensor() succeeds. VRX exposes no
// IMag hardware, so an absent sensor contributes an empty local description
// and the service continues with its real IMU and camera providers.
.text
.global vrx_trackingservice_mag
vrx_trackingservice_mag:
    ldr x0, [sp, #0x2d8]
    cbz x0, missing
    ldr x8, [x0]
    ldr x9, [x8]
    add x8, sp, #0x340
    blr x9
    b resume
missing:
    add x8, sp, #0x340
    movi v0.2d, #0000000000000000
    stp q0, q0, [x8]
    stp q0, q0, [x8, #0x20]
    stp q0, q0, [x8, #0x40]
    str q0, [x8, #0x60]
resume:
    b resume_site
