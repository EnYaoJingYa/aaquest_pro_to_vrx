// Offline ARM64 adapter for the injected ControllerGlue factory stub.
// The stock function expects its filter at [sp] and timeout at [sp, #0x20]
// before the stub creates its own 32-byte frame.
.text
.balign 4
.global vrx_cms_probe_factory
.type vrx_cms_probe_factory, %function
vrx_cms_probe_factory:
    stp x29, x30, [sp, #-16]!
    mov x29, sp
    sub sp, sp, #0x60
    str x1, [sp]
    str x2, [sp, #0x20]
    str xzr, [sp, #0x40]
    mov x9, x0
    add x8, sp, #0x40
    blr x9
    ldr x0, [sp, #0x40]
    add sp, sp, #0x60
    ldp x29, x30, [sp], #16
    ret
.size vrx_cms_probe_factory, .-vrx_cms_probe_factory
