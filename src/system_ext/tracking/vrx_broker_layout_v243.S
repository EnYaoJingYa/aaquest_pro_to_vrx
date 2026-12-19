.text
.p2align 2
.global vrx_layout
// On the VRX generic platform path, the v74 host registers three additional
// regions unconditionally. Reuse the original vector growth routine and
// the normal broker constructors, policies, callbacks and error handling.
// Only storage types are listed. No sample or validity flag is written.
vrx_layout:
    mov w9, #8
    strb w9, [sp, #8]
    add x0, sp, #0x20
    add x1, sp, #8
    bl vector_append
    mov w9, #15
    strb w9, [sp, #8]
    add x0, sp, #0x20
    add x1, sp, #8
    bl vector_append
    // Types 16 and 17 share broker host type 3.
    mov w9, #3
    strb w9, [sp, #8]
    add x0, sp, #0x20
    add x1, sp, #8
    bl vector_append
    b resume_layout
