.text
.global vrx_camera_layout
// Wrap the v74 copy of the camera configuration's layout name only.
// x0 = destination, x1 = libc++ device type, [sp+0xa0] = OVR MuxState.
// Keep the original string for other devices, formats and camera groups.
vrx_camera_layout:
    ldr x9, [x1]
    adr x10, unknown
    ldr x10, [x10]
    cmp x9, x10
    b.ne original
    ldr x9, [sp, #0xa0]
    ldp x10, x11, [x9, #0xf8]
    sub x11, x11, x10
    cmp x11, #480
    b.ne original
    mov w12, #0
    adr x13, orientations
    mov w14, #640
    movk x14, #480, lsl #32
lens:
    ldr x11, [x10]             // ordered id and stream key 0
    cmp x11, x12
    b.ne original
    ldr x11, [x10, #8]
    cmp x11, x14
    b.ne original
    ldr w11, [x10, #16]
    cmp w11, #640
    b.lo original
    ldrh w11, [x10, #20]
    cmp w11, #1                 // Y8
    b.ne original
    ldr w11, [x10, #44]
    ldrb w15, [x13, x12]
    cmp w11, w15
    b.ne original
    add x10, x10, #120
    add w12, w12, #1
    cmp w12, #4
    b.ne lens
    adr x1, layout
original:
    b copy_name
.balign 8
unknown:
    .byte 14
    .ascii "Unknown"
orientations:
    .byte 2, 4, 1, 1
.balign 8
layout:
    .byte 16
    .asciz "Seacliff"
    .zero 14
