// Called from the original v74 state stream. The initial enumeration can
// precede either Nordic address. Keep the original lookup for known devices.
.text
.global vrx_lookup
vrx_lookup:
    stp x29, x30, [sp, #-64]!
    mov x29, sp
    bl lookup
    cbnz x0, done
    // x19 = ControllerGlue, x25 = converted PairedControllerInfo (0x318).
    ldr w8, [x25]
    cmp w8, #10
    b.ne missing
    ldrb w8, [x25, #16]
    cmp w8, #1
    b.ne missing
    ldr x8, [x25, #8]
    cbz x8, missing
    lsr x8, x8, #48
    cbnz x8, missing
    ldr x8, [x25, #0x68]
    adr x9, model
    ldr x10, [x9]
    cmp x8, x10
    b.ne missing
    ldr w8, [x25, #0x70]
    ldr w10, [x9, #8]
    cmp w8, w10
    b.ne missing
    ldr x8, [x25, #0x128]
    cmp x8, #0x260
    b.eq valid
    cmp x8, #0x250
    b.ne missing
valid:
    mov x0, x25
    bl assign_slot
    cmp x0, #1
    b.hi missing
    str x0, [sp, #48]
    // leaveStreamingMode joins this worker while holding the mode mutex.
    // Never wait for that mutex in this callback. The HMD branch at a081c
    // uses the slots guard only, unlike the separate self-tracked branch.
    add x0, x19, #0xb8
    bl lock_slots
    add x8, x19, #0x98
    ldarb w8, [x8]
    tbz w8, #0, release
    add x9, x19, #0xa0
    ldr x1, [sp, #48]
    ldr x10, [x9, x1, lsl #3]
    cbnz x10, release
    ldr x10, [x19, #0x418]
    cbz x10, release
    ldr x10, [x19, #0x3a0]
    cbz x10, release
    // Same exclusive slot guard layout as ControllerGlue::init at 9fc48.
    add x8, x19, #0xb8
    mov x10, #1
    stp x8, x10, [sp, #16]
    str x9, [sp, #32]
    mov x0, x19
    mov x2, x25
    mov x3, xzr
    add x4, sp, #16
    bl initialize
    ldr x8, [sp, #32]
    ldr x9, [sp, #48]
    ldr x0, [x8, x9, lsl #3]
    cbz x0, release
    bl enable
release:
    add x0, x19, #0xb8
    bl unlock_slots
    mov x0, x19
    mov x1, x24
    bl lookup
    b done
missing:
    mov x0, xzr
done:
    ldp x29, x30, [sp], #64
    ret
model:
    .ascii "Lenovo VRX\0\0"

