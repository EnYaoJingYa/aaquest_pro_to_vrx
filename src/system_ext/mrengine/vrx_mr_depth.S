// v74 libmrengine.so. Preserve the original float/byte and stride variants.
.text
.p2align 2
.global entries
entries:
    b float3
    b float4
    b byte3
    b byte4
    b forwarded
    b estimate

// Both the producer and downstream copy must obtain the same capacity.
// Reserve at least one point per VRX tracking pixel for nonempty models.
forwarded:
    stp x29, x30, [sp, #-16]!
    mov x29, sp
    blr x1
    ldp x29, x30, [sp], #16
    b reserve
estimate:
    fcvtzu x0, s0
reserve:
    cbz x0, done
    mov w8, #0xb000
    movk w8, #4, lsl #16
    cmp x0, x8
    b.hs done
    stp x0, x30, [sp, #-16]!
    mov x3, x0
    adr x2, allocation
    adr x1, tag
    mov w0, #4
    bl log_print
    ldp x0, x30, [sp], #16
    mov w0, #0xb000
    movk w0, #4, lsl #16
done:
    ret

// At each entry x0=columns, x28=requested rows. x19 points to
// {capacity, data, used, used, optional confidence descriptor}.
// The original function saves LR and reloads s0/s2 at the entry.
.macro writer name, height, confidence, conf_data, conf_stride, resume, empty
\name:
    mov x1, \height
    mov w2, \confidence
    mov x3, \conf_data
    mov x4, \conf_stride
    bl check_grid
    cbz w8, 1f
    b \empty
1:
    ldp s0, s2, [x20, #12]
    b \resume
.endm
writer float3, x23, w27, x25, x22, resume0, empty0
writer float4, x23, w27, x25, x22, resume1, empty1
writer byte3,  x22, w26, x24, x25, resume2, empty2
writer byte4,  x22, w26, x24, x25, resume3, empty3

check_grid:
    ldp x6, x9, [x19]
    mov x7, xzr
    cbz x9, reject
    // Original writers add the tensor offset to the base at sp+8.
    // Reject missing inputs before pointer arithmetic, including on resume.
    ldr x8, [sp, #8]
    cbz x8, reject
    cbz x21, reject
    tbnz x1, #63, reject
    cmp x28, x1
    b.hi reject
    umulh x8, x0, x28
    cbnz x8, reject
    mul x8, x0, x28
    lsr x9, x8, #31
    cbnz x9, reject
    cmp x8, x6
    b.hi reject
    cbz w2, valid
    cbz x3, reject
    cbz x4, reject
    ldr x9, [x19, #32]
    cbz x9, reject
    ldp x7, x9, [x9]
    cbz x9, reject
    cmp x8, x7
    b.hi reject
valid:
    mov w8, wzr
    ldr x9, [x20, #32]
    cbnz x9, checked
    adr x2, first_grid
    b report
reject:
    mov w8, #1
    adr x2, bad_grid
report:
    stp x0, x30, [sp, #-32]!
    str x8, [sp, #16]
    mov x3, x0
    mov x4, x1
    mov x5, x28
    adr x1, tag
    add w0, w8, #4
    bl log_print
    ldr x8, [sp, #16]
    ldp x0, x30, [sp], #32
checked:
    ret
tag: .asciz "VrxMrDepth"
allocation: .asciz "reserve points %lu -> 307200"
first_grid: .asciz "grid=%lux%lu rows=%lu capacity=%lu confidence=%lu"
bad_grid: .asciz "reject grid=%lux%lu rows=%lu capacity=%lu confidence=%lu"
