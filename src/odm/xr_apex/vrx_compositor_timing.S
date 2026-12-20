// v74 InitializeSliceTiming. The two original masks use (deviceType - 260).
// Keep the index local. Bit zero enables the timer and adaptive kickoff paths.
// Neither the device type nor the display profile is changed.
.text
.p2align 2
.global vrx_slice_index
.type vrx_slice_index, %function
vrx_slice_index:
    sub     w8, w21, #260
    cmn     w21, #1
    b.ne    .Lslice_done
    bl      .Lvrx_index
    mov     w8, w0
.Lslice_done:
    b       quest_slice_resume

.org 0x18
    b       .Lwindow_mode
    b       .Lnext_target

.org 0x20
    sub     w19, w8, #260
    cmn     w8, #1
    b.ne    .Lack_done
    bl      .Lvrx_index
    mov     w19, w0
.Lack_done:
    b       quest_ack_resume

.org 0x38
    b       .Lauto_refresh

// Only reached when the native vsync_timing read failed. x23 is still
// CompositorVR here. Prefer the kernel record whenever it was available.
.org 0x40
    mov     w8, #0x4378
    ldr     w9, [x23, x8]
    cmn     w9, #1
    b.ne    .Ldonor
    // Only the guarded selector above can enable slice timing on type -1.
    // 4bc328 stores the final GPU probe result, not just the requested flag.
    add     x9, x23, #0x13, lsl #12
    ldrb    w9, [x9, #0x1b0]
    cbz     w9, .Ldonor
    add     x8, x23, x8
    ldr     w9, [x8, #0x138]
    ldr     w10, [x8, #0x13c]
    adr     x11, .Lmode
    ldp     w12, w13, [x11]
    cmp     w9, w12
    ccmp    w10, w13, #0, eq
    b.ne    .Lmode_fail

    // Require the native SDE internal display, not externalvsyncevent,
    // lineptr, a virtual display, or the synthetic frame clock.
    ldr     x8, [x25, #0x78]
    cbz     x8, .Lsource_fail
    ldr     w9, [x8, #0x90]
    cmp     w9, #1
    b.ne    .Lsource_fail
    ldr     w9, [x8, #0xb8]
    tbnz    w9, #31, .Lsource_fail
    ldrb    w9, [x8, #0x188]
    cbnz    w9, .Lsource_fail
    ldrb    w9, [x8, #0xa0]
    tbz     w9, #0, .Lsource_fail
    ldr     x0, [x8, #0xb0]
    cbz     x0, .Lsource_fail
    adr     x1, .Levent
    bl      quest_strcmp
    cbnz    w0, .Lsource_fail
    ldr     x0, [x25, #0x78]
    bl      quest_refresh
    fcvtas  w8, s0
    adr     x9, .Lmode
    ldr     w10, [x9, #8]
    cmp     w8, w10
    b.ne    .Lmode_fail

    // Vsync::Init clears count and the 16 timestamps (6f3728).
    // The event thread publishes count before the newest slot (6f30e0).
    // A torn snapshot, wrap, or stale timestamp defers ACK until another frame.
    // Read the clock *after* the timestamp pair. Otherwise a legitimate
    // event between clock_gettime and LDAR looks like an unsigned age wrap.
    mov     w15, #1
.Lsnapshot:
    ldr     x8, [x25, #0x78]
    add     x9, x8, #0x180
    ldar    w10, [x9]
    cmp     w10, #2
    b.lo    .Levent_fail
    sub     w11, w10, #1
    sub     w12, w10, #2
    and     w11, w11, #15
    and     w12, w12, #15
    add     x8, x8, #0x100
    ldr     x13, [x8, w11, uxtw #3]
    ldr     x14, [x8, w12, uxtw #3]
    dmb     ishld
    ldr     w11, [x9]
    cmp     w11, w10
    b.eq    .Lstable
    cbz     w15, .Levent_fail
    mov     w15, wzr
    b       .Lsnapshot
.Lstable:
    cbz     x14, .Levent_fail
    stp     x13, x14, [sp, #-32]!
    bfi     x10, x15, #32, #32
    stp     x9, x10, [sp, #16]
    bl      quest_monotonic_ns
    ldp     x9, x12, [sp, #16]
    ldp     x13, x14, [sp], #32
    lsr     x15, x12, #32
    ldar    w11, [x9]
    cmp     w11, w12
    b.eq    .Lcheck_time
    // Callback raced the clock read. Use one bounded, fresh snapshot.
    // w15 is caller-saved, so keep the retry budget across the call.
    cbz     w15, .Levent_fail
    mov     w15, wzr
    b       .Lsnapshot
.Lcheck_time:
    adr     x8, .Lmode
    ldp     w9, w10, [x8, #20]
    sub     x11, x0, x13
    cmp     x11, x9, lsl #1
    b.hi    .Levent_fail
    sub     x11, x13, x14
    sub     x11, x11, x9
    add     x11, x11, x10
    cmp     x11, x10, lsl #1
    b.hi    .Levent_fail

    // One sample per eight SDE events. No per-frame logging or changes to
    // the device profile. Arguments are monotonic nanoseconds before logging.
    tst     w12, #7
    b.ne    .Ltimed
    sub     sp, sp, #128
    stp     x0, x13, [sp]
    stp     x14, x12, [sp, #16]
    adr     x0, .Ldiagnostic_key
    add     x1, sp, #32
    bl      quest_property_get
    cmp     w0, #1
    b.ne    .Ltrace_done
    ldrb    w8, [sp, #32]
    cmp     w8, #68
    b.eq    .Ltrace
    cmp     w8, #86
    b.ne    .Ltrace_done
.Ltrace:
    ldp     x4, x5, [sp]
    ldp     x6, x3, [sp, #16]
    sub     x6, x5, x6
    mov     w0, #4
    adr     x1, .Ltag
    adr     x2, .Ldiagnostic_fmt
    bl      quest_log
.Ltrace_done:
    add     sp, sp, #128
.Ltimed:
    // Retry at WarpToScreen's own timing boundary (4afd7c). On re-entry
    // apply v74's disableACK override/default in exactly the original order.
    ldrb    w8, [x25, #0x24]
    cbnz    w8, .Lpublish
    adrp    x0, quest_disable_ack
    add     x0, x0, :lo12:quest_disable_ack
    bl      quest_get_bool
    ldrb    w8, [x0, #1]
    cbnz    w8, .Loverride
    adrp    x0, quest_ack_default
    add     x0, x0, :lo12:quest_ack_default
.Loverride:
    ldrb    w8, [x0]
    cbnz    w8, .Lpublish
    mov     w8, #1
    strb    w8, [x25, #0x24]
    adr     x2, .Lready
    bl      .Llog
.Lpublish:
    adr     x8, .Lmode
    ldp     w9, w10, [x8, #4]
    ldp     w11, w12, [x8, #12]
    str     w11, [x22]
    str     w9, [x21]
    str     w12, [x19]
    str     w10, [x20]
    mov     w0, #1
    b       quest_vsync_done

.Lmode_fail:
    adr     x2, .Lwrong_mode
    b       .Ldefer
.Lsource_fail:
    adr     x2, .Lwrong_source
    b       .Ldefer
.Levent_fail:
    adr     x2, .Lunstable
.Ldefer:
    ldrb    w8, [x25, #0x24]
    strb    wzr, [x25, #0x24]
    cbz     w8, .Lclear
    bl      .Llog
.Lclear:
    str     wzr, [x22]
    str     wzr, [x21]
    str     wzr, [x19]
    str     wzr, [x25, #0x18]
    str     wzr, [x25, #0x1c]
    // Match the stock unsupported-device fallback's refresh output.
    ldr     x0, [x25, #0x78]
    cbz     x0, .Lno_clock
    bl      quest_refresh
    fcvtas  w8, s0
    cmp     w8, #0
    csel    w8, w8, wzr, gt
    str     w8, [x20]
    b       .Lfailed
.Lno_clock:
    str     wzr, [x20]
.Lfailed:
    mov     w0, wzr
    b       quest_vsync_done
.Llog:
    mov     w0, #4
    adr     x1, .Ltag
    b       quest_log
.Ldonor:
    ldr     x0, [x25, #0x78]
    b       quest_vsync_resume

// All sites are in non-leaf functions with x30 saved.
// An unknown non-VRX board retains the original out-of-range index.
.Lvrx_index:
    stp     x29, x30, [sp, #-112]!
    mov     x29, sp
.macro match key, value, len
    adr     x0, \key
    add     x1, sp, #16
    bl      quest_property_get
    cmp     w0, #\len
    b.ne    .Lother
    add     x0, sp, #16
    adr     x1, \value
    bl      quest_strcmp
    cbnz    w0, .Lother
.endm
    match .Lbrand_key, .Lbrand, 6
    match .Ldevice_key, .Ldevice, 4
    match .Lmodel_key, .Lmodel, 3
    mov     w0, wzr
    b       .Lreturn
.Lother:
    mov     w0, #-261
.Lreturn:
    ldp     x29, x30, [sp], #112
    ret
// v74 DisplaySurface selects a single EGL buffer for this GPU. In that
// mode the compositor may write while VRX scans the very same allocation.
// Use the existing WindowSurface mode 1 (EGL_BACK_BUFFER at 704784,
// eglSwapBuffers at 704b88). Keep the matching auto-refresh state on
// activation. The protected flag, format, timestamps and sync stay native.
.Lwindow_mode:
    stp     x0, x30, [sp, #-16]!
    bl      .Lpanel_surface
    mov     w1, w0
    ldp     x0, x30, [sp], #16
    b       quest_window_resume

.Lauto_refresh:
    cset    w1, lt
    cbz     w1, .Lrefresh_done
    stp     x0, x9, [sp, #-16]!
    bl      .Lpanel_surface
    mov     w1, #1
    cbz     w0, .Lrestore_window
    // Retain the native swap interval, present fences and protected surface.
    // The ACK gate controls scheduling only. It cannot prove a buffer is on screen.
    mov     w1, wzr
.Lrestore_window:
    ldp     x0, x9, [sp], #16
.Lrefresh_done:
    b       quest_refresh_resume

.Lpanel_surface:
    ldp     w8, w9, [x19, #0x30]
    adr     x10, .Lmode
    ldp     w10, w11, [x10]
    cmp     w8, w10
    ccmp    w9, w11, #0, eq
    b.ne    .Lother_surface
    stp     x29, x30, [sp, #-16]!
    bl      .Lvrx_index
    cmp     w0, #0
    cset    w0, eq
    ldp     x29, x30, [sp], #16
    ret
.Lother_surface:
    mov     w0, wzr
    ret

// At 4ad064 v74 has clamped the requested *integer* display index,
// tolerating a lag up to one tick for front-buffer scanout. On BLAST the
// previous dequeue may already have crossed that edge. Retarget before
// layer selection and pose prediction, never after WarpToScreen begins.
// Leave the stock 6 ms late-slice guard, GPU fences and wake times intact.
.Lnext_target:
    fmov    d8, d0
    mov     w8, #0x4378
    ldr     w9, [x19, x8]
    cmn     w9, #1
    b.ne    .Ltarget_done
    add     x8, x19, x8
    ldr     w9, [x8, #0x138]
    ldr     w10, [x8, #0x13c]
    adr     x11, .Lmode
    ldp     w12, w13, [x11]
    cmp     w9, w12
    ccmp    w10, w13, #0, eq
    b.ne    .Ltarget_done
    add     x8, x19, #0x13, lsl #12
    ldrb    w9, [x8, #0x1b0]
    cbz     w9, .Ltarget_done
    // Only the verified VRX panel uses timer sampling with device type -1.
    // The same source and monitor fields are checked by the ACK gate.
    ldr     x0, [x24, #0x18]
    cbz     x0, .Ltarget_done
    ldr     w8, [x0, #0x90]
    cmp     w8, #1
    b.ne    .Ltarget_done
    ldrb    w8, [x0, #0x188]
    cbnz    w8, .Ltarget_done
    ldrb    w8, [x0, #0xa0]
    tbz     w8, #0, .Ltarget_done
    ldr     w8, [x0, #0xb8]
    tbnz    w8, #31, .Ltarget_done
    ldr     x0, [x0, #0xb0]
    cbz     x0, .Ltarget_done
    adr     x1, .Levent
    bl      quest_strcmp
    cbnz    w0, .Ltarget_done
    ldr     x0, [x24, #0x18]
    bl      quest_refresh
    fcvtas  w8, s0
    adr     x9, .Lmode
    ldr     w9, [x9, #8]
    cmp     w8, w9
    b.ne    .Ltarget_done
    ldr     x0, [x24, #0x18]
    bl      quest_frame_now
    fsub    d1, d0, d8
    fcmp    d1, #0.0
    b.le    .Ltarget_done
    fmov    d2, #1.0
    fcmp    d1, d2
    b.hs    .Ltarget_done
    frintp  d8, d0
.Ltarget_done:
    fmov    d0, d8
    b       quest_target_resume

.Lbrand_key:  .asciz "ro.product.vendor.brand"
.Ldevice_key: .asciz "ro.product.vendor.device"
.Lmodel_key:  .asciz "ro.product.vendor.model"
.Lbrand:      .asciz "Lenovo"
.Ldevice:     .asciz "kona"
.Lmodel:      .asciz "VRX"
.p2align 2

.Ldiagnostic_key: .asciz "log.tag.VrxCompat"
.Ldiagnostic_fmt: .asciz "VrxCompat sde n=%u now=%llu vs=%llu dt=%llu"
.Levent:        .asciz "/sys/class/drm/sde-crtc-0/vsync_event"
.Ltag:          .asciz "VrxDisplay"
.Lready:        .asciz "VRX timing ACK on: SDE cadence confirmed"
.Lwrong_mode:   .asciz "VRX timing ACK off: mode"
.Lwrong_source: .asciz "VRX timing ACK off: source"
.Lunstable:     .asciz "VRX timing ACK off: cadence"
.p2align 2
.ascii "VRXDSI01"
.Lmode:
    .word VRX_WIDTH, VRX_HEIGHT, VRX_HZ, VRX_FIRST, VRX_TOTAL
    .word VRX_PERIOD, VRX_TOLERANCE
