// Quest Pro v74 libguardian.so, limited to InputSourceView::GetLowestPoint.
// The first 24 bytes replace a retired automatic-floor block at 0x19ca2c.
// The rest replaces the controller geometry loop at 0x4e6dec. Offsets in
// the final image are fixed, so external branches are relative to their PC.
.text
.balign 4
raw_contact:
    // x10 = x11 + 56 * slot, slot already checked by v74. Mark the private
    // result valid and put 1 or 57 in its zero-initialised padding byte.
    sub     w12, w10, w11
    mov     w13, #257
    add     w12, w13, w12, lsl #8
    strh    w12, [x19, #28]
    b       . + (0x4e682c - 0x19ca3c)    // store located aim pose and unlock
    nop

.org 24
returned:
    ldrb    w8, [sp, #29]
    cbz     w8, . + (0x4e7150 - 0x4e6df0) // no valid controller sample
    b       height
check_caller:
    ldr     x12, [x29, #8]
    adr     x13, returned
    cmp     x12, x13
    b.ne    ordinary
    b       . + (0x19ca2c - 0x4e6e08)
ordinary:
    str     q1, [sp, #48]               // original 0x4e68b4
    b       . + (0x4e68b8 - 0x4e6e10)
height:
    // Seven outer emitters in S1154 aim space per hand, Q10 metres.
    adr     x9, vertices
    add     x9, x9, x8, lsr #1
    add     x10, x9, #28
    ldp     s0, s1, [sp]
    ldp     s2, s3, [sp, #8]
    ldr     s16, [sp, #20]
    // Row Y of R(x,y,z,w). Evaluate only a dot product per contact point.
    fmul    s4, s2, s3
    fmadd   s4, s0, s1, s4
    fadd    s4, s4, s4
    fmul    s5, s0, s0
    fmadd   s5, s2, s2, s5
    fadd    s5, s5, s5
    fmov    s7, #1.0
    fsub    s5, s7, s5
    fmul    s6, s1, s2
    fmsub   s6, s0, s3, s6
    fadd    s6, s6, s6
    mov     v4.s[1], v5.s[0]
    mov     v4.s[2], v6.s[0]
    // s7 starts at +1 m, strictly above every possible signed projection.
point:
    ldr     s0, [x9], #4
    sshll   v0.8h, v0.8b, #0
    sshll   v0.4s, v0.4h, #0
    scvtf   v0.4s, v0.4s, #10
    fmul    v0.4s, v0.4s, v4.4s
    faddp   v0.4s, v0.4s, v0.4s
    faddp   s0, v0.2s
    fmin    s7, s7, s0
    cmp     x9, x10
    b.ne    point
    fadd    s0, s16, s7
    b       . + (0x4e7160 - 0x4e6e8c)

.org 24 + 0x4e6e90 - 0x4e6dec
vertices:
    .space 56
