// Quest Pro v74 Guardian, ARM64. BASE is supplied by guardian_mr_button.py.
// The appended page contains no writable state or dynamic relocations.
.text
.balign 4
base:
    .word raw - base, height - base, qualify - base
    .word snapshot - base, project - base, updated - base, unavailable - base
    .word first - base, held - base, missed - base, release - base
.macro resume pc
    b base + (\pc - BASE)
.endm
.macro from pc
    // Compare a saved return address with the load-relative PC, without
    // assuming where the Android linker mapped this copy of the library.
    adr x13, base
    sub x12, x13, x12
    mov w13, #((BASE - \pc) & 65535)
    movk w13, #((BASE - \pc) >> 16), lsl #16
    cmp x12, x13
.endm
.macro event msg
    // Only on a transition. The brush arguments and the link to the
    // unmodified publisher must survive the diagnostic call.
    stp x29, x30, [sp, #-80]!
    stp x0, x1, [sp, #16]
    stp x8, x9, [sp, #32]
    stp x10, x11, [sp, #48]
    str q2, [sp, #64]
    adr x0, \msg
    bl trace
    ldr q2, [sp, #64]
    ldp x10, x11, [sp, #48]
    ldp x8, x9, [sp, #32]
    ldp x0, x1, [sp, #16]
    ldp x29, x30, [sp], #80
.endm

raw:
    // Only GetLowestPoint and the roomscale pointer request S1154 aim.
    // v74 has already added its origin to the OpenXR position in d0/s2.
    ldr x12, [x29, #8]
    from 0x4e6dec
    b.eq measured
    ldr x12, [x29, #8]
    from 0x4100a4
    b.eq measured
    str q1, [sp, #48]
    resume 0x4e68b8
measured:
    // v74 accepts either position bit. For measuring require valid AND
    // tracked rotation and position. No visual extrapolation into a boundary.
    ldrb w12, [x10, #16]
    and w12, w12, #15
    cmp w12, #15
    b.ne invalid
    fmul v3.4s, v1.4s, v1.4s
    faddp v3.4s, v3.4s, v3.4s
    faddp s3, v3.2s
    fmov s4, #1.0
    fabd s3, s3, s4
    mov w12, #0x3c800000
    fmov s4, w12
    fcmp s3, s4
    b.hs invalid
    // In a zeroed optional result byte 29 identifies the actual hand.
    sub w12, w10, w11
    mov w13, #257
    add w12, w13, w12, lsl #8
    strh w12, [x19, #28]
    resume 0x4e682c
invalid:
    resume 0x4e68f4

height:
    ldrb w8, [sp, #29]
    cbz w8, no_contact
    adr x9, vertices
    // Byte 1/57 selects seven float triples per hand (84 bytes).
    cmp w8, #1
    add x10, x9, #84
    csel x9, x9, x10, eq
    add x10, x9, #84
    ldp s0, s1, [sp]
    ldp s2, s3, [sp, #8]
    ldr s16, [sp, #20]
    // Row Y of the rotation matrix of the S1154 aim quaternion.
    fmul s4, s2, s3
    fmadd s4, s0, s1, s4
    fadd s4, s4, s4
    fmul s5, s0, s0
    fmadd s5, s2, s2, s5
    fadd s5, s5, s5
    fmov s7, #1.0
    fsub s5, s7, s5
    fmul s6, s1, s2
    fmsub s6, s0, s3, s6
    fadd s6, s6, s6
    fneg s17, s7
point:
    ldp s0, s1, [x9]
    ldr s2, [x9, #8]
    add x9, x9, #12
    fmul s0, s0, s4
    fmadd s0, s1, s5, s0
    fmadd s0, s2, s6, s0
    fmin s7, s7, s0
    fmax s17, s17, s0
    cmp x9, x10
    b.ne point
    fadd s0, s16, s7
    // Require the whole rim below the aim origin before authorizing
    // automatic lowering. A normal UI-pointing pose cannot arm the dialog.
    // Use the private callback's optional padding to allow thumbstick trim.
    fcmp s17, #0.0
    b.mi contact_ok
    ldr x12, [x29, #8]
    from 0x19ccfc
    b.ne contact_ok
    fmov w8, s0
    lsr w9, w8, #8
    movz x10, #0x101, lsl #32
    resume 0x4e716c
contact_ok:
    resume 0x4e7160
no_contact:
    resume 0x4e7150
qualify:
    ldr x8, [x19, #32]
    tbz x0, #40, accept
    ldrb w9, [x20, #0x1a8]
    cbz w9, skip
    fmov s9, w0
    fsub s1, s9, s9
    fcmp s1, #0.0
    b.vs skip
    mov w9, #1
    strb w9, [x8]
    ldr x0, [x20, #0x140]
    ldr x8, [x0]
    ldr x8, [x8, #0x210]
    blr x8
    fmov s8, s0
    resume 0x19cd58
accept:
    resume 0x19cd08
skip:
    resume 0x19cdc8

snapshot:
    // Local byte 3 is padding between v74 input flags and the pose.
    ldurb w8, [x29, #-20]
    ldurb w9, [x29, #-19]
    strb w9, [sp, #0x43]
    resume 0x4100a8
project:
    // Only the roomscale call tail-dispatched through 0x411a7c. The
    // controller sample already read by this very update owns both the
    // pointer and its plane hit. Preserve all other calls, including hands.
    ldr x12, [x29, #8]
    from 0x410178
    b.ne ordinary
    ldrb w12, [x19, #3]
    cbz w12, ordinary
    ldur q0, [x19, #4]
    ldr q1, [x19, #16]
    str q0, [x8]
    stur q1, [x8, #12]
    mov w12, #1
    strb w12, [x8, #28]
    ret
ordinary:
    br x9

// Each v74 grid has 12 extra zeroed bytes, freed on redrawing or exiting.
// At grid+0xa0000: +20 plane Y, +24 has ink, +25 stroke accepted,
// +26 interrupted, +27 latest pointer slot, +28 stroke owner.
// Never hold world coordinates in a process global across maps.
updated:
    ldr x10, [x19, #0x50]
    ldrb w11, [sp, #0x43]
    strb wzr, [sp, #0x43]
    cbz x10, updated_done
    add x10, x10, #0xa0, lsl #12
    strb w11, [x10, #27]
    ldrb w12, [sp, #0x40]
    cbz w12, break_pose
    ldrb w12, [sp, #0x41]
    cbz w12, break_hit
    // A change of pointer can occur between two paint callbacks. Break
    // immediately, even if the old pointer is back by the next callback.
    ldrb w12, [x10, #25]
    cbz w12, check_plane
    ldrb w12, [x10, #28]
    cmp w11, w12
    b.ne break_owner
check_plane:
    ldrb w12, [x10, #24]
    cbz w12, updated_done
    ldr s0, [sp, #0x64]
    ldr s1, [x10, #20]
    fabd s0, s0, s1
    ldr s2, plane_epsilon
    fcmp s0, s2
    b.hi break_hit
    str s1, [sp, #0x64]
updated_done:
    ldp q0, q1, [sp, #0x40]
    resume 0x41017c
break_hit:
    ldrh w11, [x10, #25]
    cmp w11, #1
    b.ne already_broken
    event lost_hit
    b already_broken
break_owner:
    ldrb w11, [x10, #26]
    cbnz w11, already_broken
    event changed
    b already_broken
break_pose:
    ldrh w11, [x10, #25]
    cmp w11, #1
    b.ne already_broken
    event lost_pose
already_broken:
    strb wzr, [sp, #0x41]
    mov w11, #1
    strb w11, [x10, #26]
    b updated_done
unavailable:
    ldr x10, [x19, #0x50]
    cbz x10, unavailable_done
    add x10, x10, #0xa0, lsl #12
    ldrh w11, [x10, #25]
    cmp w11, #1
    b.ne unavailable_done
    event lost_pose
    mov w11, #1
    strb w11, [x10, #26]
unavailable_done:
    ldp q0, q1, [sp, #0x40]
    resume 0x4101c4

// d24 = grid coordinates. Reject nonfinite or clipped points. v74 clamps
// the centre to 3..252 and paints a two-cell radius using a 5x5 kernel.
.macro validate bad
    fminp s25, v24.2s
    fmaxp s26, v24.2s
    fmov s27, #3.0
    fcmp s25, s27
    b.lt \bad
    mov w12, #253
    scvtf s27, w12
    fcmp s26, s27
    b.hs \bad
    ldr s25, [x19, #0xa0]
    fsub s26, s25, s25
    fcmp s26, #0.0
    b.vs \bad
.endm
.macro same_plane bad
    ldr s26, [x10, #20]
    fabd s25, s25, s26
    ldr s27, plane_epsilon
    fcmp s25, s27
    b.hi \bad
.endm
.macro distance
    ldur d25, [x19, #0x74]
    fsub v25.2s, v25.2s, v24.2s
    fmul v25.2s, v25.2s, v25.2s
    faddp s25, v25.2s
.endm
first:
    add x10, x0, #0xa0, lsl #12
    strb wzr, [x10, #25]
    ldrb w11, [x19, #0x7d]
    cbz w11, reject_first
    ldr d24, [x1]
    validate reject_first
    ldrb w11, [x10, #24]
    cbz w11, new_grid
    same_plane reject_first
    distance
    fmov s26, #4.0
    fcmp s25, s26
    b.hi reject_first
    b start_stroke
new_grid:
    // There is no previous mark to compare with yet. The projected plane
    // may have changed after manual confirmation if a room was selected.
    // Read the same GuardianMapDataMgr the v74 projector used. Query the
    // optional preference once here, never in the continuous sample loop.
    ldrb w11, [x10, #27]
    cbz w11, capture_plane
    stp x10, x30, [sp, #-32]!
    stp x0, x1, [sp, #16]
    ldr x0, [x19, #0x40]
    ldr x0, [x0, #0x60]
    ldr x8, [x0]
    ldr x8, [x8, #0x1d8]
    blr x8
    mov x11, x0
    ldp x0, x1, [sp, #16]
    ldp x10, x30, [sp], #32
    ldr s25, [x19, #0xa0]
    tst x11, #0xff00000000
    b.eq capture_plane
    fmov s26, w11
    fabd s26, s25, s26
    ldr s27, plane_epsilon
    fcmp s26, s27
    b.hi conflict
capture_plane:
    str s25, [x10, #20]
start_stroke:
    ldrb w11, [x10, #27]
    strb w11, [x10, #28]
    mov w11, #257
    strh w11, [x10, #24]
    strb wzr, [x10, #26]
    event accepted
    resume 0x4f2b28
conflict:
    event disagreed
    resume 0x4105c4
reject_first:
    event rejected
    resume 0x4105c4

missed:
    cbnz w8, valid_hit
    ldr x10, [x19, #0x50]
    add x10, x10, #0xa0, lsl #12
    b reject_held
valid_hit:
    resume 0x4108ac
held:
    ldr x10, [x19, #0x50]
    add x10, x10, #0xa0, lsl #12
    ldrb w11, [x10, #25]
    cbz w11, reject_held
    ldrb w11, [x10, #27]
    ldrb w12, [x10, #28]
    cmp w11, w12
    b.ne reject_held
    mov v24.8b, v2.8b
    validate reject_held
    same_plane reject_held
    distance
    // Native interpolation takes up to 100 steps of 0.1 grid cells.
    // A discontinuity must rejoin the last brush footprint before resuming.
    ldrb w11, [x10, #26]
    mov w12, #100
    scvtf s26, w12
    fmov s27, #4.0
    cmp w11, #0
    fcsel s26, s26, s27, eq
    fcmp s25, s26
    b.hi reject_held
    cbz w11, continuous
    event rejoined
continuous:
    strb wzr, [x10, #26]
    ldp s1, s0, [x22, #-0x28]
    resume 0x4109b8
reject_held:
    ldrh w11, [x10, #25]
    cmp w11, #1
    b.ne held_done
    event interrupted
    mov w11, #1
    strb w11, [x10, #26]
held_done:
    resume 0x410ad4
release:
    // Close our stroke before v74's nullable context branch, even when
    // the room has already gone away. A refused start has no stroke to
    // publish or release and must not reuse the preceding native ID.
    ldr x10, [x19, #0x50]
    cbz x10, no_effect
    add x10, x10, #0xa0, lsl #12
    ldrb w11, [x10, #25]
    cbz w11, no_effect
    strb wzr, [x10, #25]
    event released
    cbz x22, no_effect
    resume 0x410b74
no_effect:
    resume 0x410c30

// Consult the same opt-in tag as the gateway. Log the actual brush plane
// and hit (integer mm), not a periodic sample or room/map identifiers.
trace:
    stp x29, x30, [sp, #-128]!
    mov x29, sp
    stp x0, x10, [sp, #16]
    adr x0, property
    add x1, sp, #32
    bl base + (0x5a03f0 - BASE)
    cbz w0, trace_done
    ldrb w8, [sp, #32]
    cmp w8, #68
    b.ne trace_done
    ldp x3, x10, [sp, #16]
    ldrb w4, [x10, #27]
    ldrb w5, [x10, #24]
    ldr s0, [x10, #20]
    // While updating the hit, x19 still contains the preceding pose.
    // Read the incoming sample from the original frame (128+80+100).
    adr x8, lost_hit
    cmp x3, x8
    b.ne cached
    ldr s1, [sp, #308]
    b convert
cached:
    ldr s1, [x19, #0xa0]
convert:
    mov w8, #1000
    scvtf s2, w8
    fmul s0, s0, s2
    fmul s1, s1, s2
    fcvtns w6, s0
    fcvtns w7, s1
    mov w0, #3
    adr x1, tag
    adr x2, fmt
    bl base + (0x59fe50 - BASE)
trace_done:
    ldp x29, x30, [sp], #128
    ret
property:    .asciz "log.tag.VrxCompat"
tag:         .asciz "VrxCompat"
fmt:         .asciz "VrxCompat boundary event=%s slot=%u ink=%u plane_mm=%d hit_mm=%d"
accepted:    .asciz "stroke_start"
rejected:    .asciz "stroke_refused"
disagreed:   .asciz "plane_conflict"
lost_hit:    .asciz "invalid_hit"
lost_pose:   .asciz "no_pose"
changed:     .asciz "slot_change"
interrupted: .asciz "stroke_gap"
rejoined:    .asciz "rejoin"
released:    .asciz "release"
.balign 4
plane_epsilon:
    .float 0.001
vertices:
    .space 168
