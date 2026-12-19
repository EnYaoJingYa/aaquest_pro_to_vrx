.text
.p2align 2
.global vrx_stage_capability
.type vrx_stage_capability, %function

// Extend the original server's device capabilities. Stage geometry and
// validity still come from VrSpacesState, as for a supported Quest device.
// At this site w8 is the device enum and x10 is the accumulated flags.
vrx_stage_capability:
    tbnz    x10, #0, .Lresume
    sub     sp, sp, #128
    stp     x8, x10, [sp]
    str     x30, [sp, #16]

    adr     x0, .Lbrand_property
    add     x1, sp, #32
    bl      quest_property_get
    cmp     w0, #6
    b.ne    .Lrestore
    add     x0, sp, #32
    adr     x1, .Lbrand
    bl      quest_strcmp
    cbnz    w0, .Lrestore

    adr     x0, .Ldevice_property
    add     x1, sp, #32
    bl      quest_property_get
    cmp     w0, #4
    b.ne    .Lrestore
    add     x0, sp, #32
    adr     x1, .Ldevice
    bl      quest_strcmp
    cbnz    w0, .Lrestore

    adr     x0, .Lmodel_property
    add     x1, sp, #32
    bl      quest_property_get
    cmp     w0, #3
    b.ne    .Lrestore
    add     x0, sp, #32
    adr     x1, .Lmodel
    bl      quest_strcmp
    cbnz    w0, .Lrestore

    ldr     x10, [sp, #8]
    orr     x10, x10, #1
    str     x10, [sp, #8]
.Lrestore:
    ldp     x8, x10, [sp]
    ldr     x30, [sp, #16]
    add     sp, sp, #128
.Lresume:
    sub     w11, w8, #0x105
    b       quest_device_capability_resume

.size vrx_stage_capability, . - vrx_stage_capability

.Lbrand_property:  .asciz "ro.product.vendor.brand"
.Ldevice_property: .asciz "ro.product.vendor.device"
.Lmodel_property:  .asciz "ro.product.vendor.model"
.Lbrand:           .asciz "Lenovo"
.Ldevice:          .asciz "kona"
.Lmodel:           .asciz "VRX"
.p2align 2
