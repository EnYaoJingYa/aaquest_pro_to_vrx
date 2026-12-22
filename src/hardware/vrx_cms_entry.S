// Only for the pinned v74 ControllerGlue::scanAndPairDevice.
// No calls are redirected before CMS checks its own foreground operation.
.text
.balign 8
.Lstart:
    // Original 0xa86f0. The bottom eight bytes are free until the
    // management factory returns. Keep the caller's complete filter.
    mov x19, x1
    str x1, [sp]
    b .Lstart + (0xa86f4 - 0x153640)

.Lfactory:
    // Both original management calls pass a unique_ptr return slot in x8.
    // Retain it across loader calls. The scan timer starts after we return.
    stp x29, x30, [sp, #-32]!
    mov x29, sp
    str x8, [sp, #16]
    str xzr, [x8]
    adr x0, .Lstart + (0x1630c0 - 0x153640)
    bl .Lstart + (0x152070 - 0x153640) // __cxa_guard_acquire
    cbz w0, .Lloaded
    adr x0, .Llibrary
    mov w1, #2 // RTLD_NOW, local
    bl .Lstart + (0x1521e0 - 0x153640) // dlopen
    cbz x0, .Lpublish
    adr x1, .Lname
    bl .Lstart + (0x1521b0 - 0x153640) // dlsym
.Lpublish:
    adr x9, .Lstart + (0x1630c0 - 0x153640)
    str x0, [x9, #8]
    mov x0, x9
    bl .Lstart + (0x152090 - 0x153640) // __cxa_guard_release
.Lloaded:
    adr x9, .Lstart + (0x1630c0 - 0x153640)
    ldr x9, [x9, #8]
    cbz x9, .Ldone
    ldr x0, [sp, #32]
    ldr x1, [sp, #64]
    blr x9
    ldr x8, [sp, #16]
    str x0, [x8]
.Ldone:
    ldp x29, x30, [sp], #32
    ret
.Llibrary:
    .asciz "/system_ext/lib64/libvrx_pair_client.so"
.Lname:
    .asciz "vrx_open_scan_v74"
