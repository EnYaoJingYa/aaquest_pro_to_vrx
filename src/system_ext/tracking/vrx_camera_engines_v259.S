.text
.global vrx_hand_setup
.global vrx_body_setup
// The two engines embed the same v74 CameraHandler at different offsets.
// Both pass a local result in x0 and PlatformServices' device string in x1.
vrx_hand_setup:
    add x16, x19, #0xdd8
    b select_layout
vrx_body_setup:
    add x16, x19, #0x540
select_layout:
    ldr x9, [x1]
    adr x10, unknown
    ldr x10, [x10]
    cmp x9, x10
    b.ne original
    add x9, x16, #0x128
    ldarb w9, [x9]
    cmp w9, #1
    b.ne original
    ldr w9, [x16, #0x28]    // camera config count
    cmp w9, #4
    b.ne original
    ldr w9, [x16, #0x68]    // v74 MonoCameraConfiguration::Type
    cmp w9, #10
    b.ne original
    ldr w9, [x16, #0xf8]    // numCameras_
    cmp w9, #4
    b.ne original
    add x11, x16, #0xe0
    ldp x9, x10, [x11]
    sub x10, x10, x9
    cmp x10, #1376            // 4 x 344 bytes
    b.ne original
    cbz x9, original
    mov w11, wzr
    adr x12, family
loop:
    ldp x13, x14, [x9]
    cmp x14, #8
    b.ne original
    cbz x13, original
    ldr x13, [x13]
    ldr x14, [x12]
    cmp x13, x14
    b.ne original
    ldrh w13, [x9, #0xf0]
    cmp w13, #1              // Y8
    b.ne original
    ldrh w13, [x9, #0xf2]
    cmp w13, #640
    b.ne original
    ldrh w13, [x9, #0xf4]
    cmp w13, #480
    b.ne original
    add x9, x9, #344
    add w11, w11, #1
    cmp w11, #4
    b.ne loop
    adr x1, layout
original:
    b construct_hand_config
.balign 8
unknown:
    .byte 14
    .ascii "Unknown"
layout:
    .byte 16
family:
    .asciz "Seacliff"
    .zero 14
