.text
.p2align 2
.global vrx_performance_profile
.type vrx_performance_profile, %function

// This entry point replaces the single call in PerformanceManager_Local.
// Other consumers of Quest's device identity keep their original behavior.
vrx_performance_profile:
    cmn     w0, #1
    b.eq    .Lcheck_vrx
    b       quest_performance_profile

.Lcheck_vrx:
    // Two saved registers followed by PROP_VALUE_MAX (92) bytes.
    stp     x29, x30, [sp, #-112]!
    mov     x29, sp

    adr     x0, .Lbrand_property
    add     x1, sp, #16
    bl      quest_property_get
    cmp     w0, #6
    b.ne    .Lunknown
    add     x0, sp, #16
    adr     x1, .Lbrand
    bl      quest_strcmp
    cbnz    w0, .Lunknown

    adr     x0, .Ldevice_property
    add     x1, sp, #16
    bl      quest_property_get
    cmp     w0, #4
    b.ne    .Lunknown
    add     x0, sp, #16
    adr     x1, .Ldevice
    bl      quest_strcmp
    cbnz    w0, .Lunknown

    adr     x0, .Lmodel_property
    add     x1, sp, #16
    bl      quest_property_get
    cmp     w0, #3
    b.ne    .Lunknown
    add     x0, sp, #16
    adr     x1, .Lmodel
    bl      quest_strcmp
    cbnz    w0, .Lunknown

    // The stock v74 profile is usable with the measured VRX clock levels.
    // The original runtime continues to calculate the actual clock limits.
    mov     w0, #1
    ldp     x29, x30, [sp], #112
    ret

.Lunknown:
    ldp     x29, x30, [sp], #112
    mov     w0, #-1
    b       quest_performance_profile

.size vrx_performance_profile, . - vrx_performance_profile

.Lbrand_property:  .asciz "ro.product.vendor.brand"
.Ldevice_property: .asciz "ro.product.vendor.device"
.Lmodel_property:  .asciz "ro.product.vendor.model"
.Lbrand:           .asciz "Lenovo"
.Ldevice:          .asciz "kona"
.Lmodel:           .asciz "VRX"
.p2align 2
