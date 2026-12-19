.text
.global vrx_wait_frame
vrx_wait_frame:
    sub sp, sp, #144
    stp x29, x30, [sp]
    str x2, [sp, #16]
    // Replay the original stack allocation before calling the rest of xrWaitFrame.
    sub sp, sp, #0x1e0
    bl quest_wait_resume
    str w0, [sp, #24]
    bl vrx_trace_enabled
    cbz w0, 2f
    ldr w3, [sp, #24]
    mov w4, #-1
    cbnz w3, 1f
    ldr x8, [sp, #16]
    cbz x8, 1f
    ldr w4, [x8, #0x20]
1:
    mov w0, #4
    adr x1, vrx_trace_tag
    adr x2, vrx_wait_message
    bl vrx_android_log
2:
    ldr w0, [sp, #24]
    ldp x29, x30, [sp], #144
    ret

.org 0x100
.global vrx_end_frame
vrx_end_frame:
    sub sp, sp, #144
    stp x29, x30, [sp]
    stp x0, x1, [sp, #16]
    bl vrx_trace_enabled
    cbz w0, 3f
    ldr x8, [sp, #24]
    cbz x8, 3f
    ldr w9, [x8]
    cmp w9, #12
    b.ne 3f
    ldr w3, [x8, #0x1c]
    mov w0, #4
    adr x1, vrx_trace_tag
    adr x2, vrx_end_message
    bl vrx_android_log
3:
    ldp x0, x1, [sp, #16]
    ldp x29, x30, [sp], #144
    // Preserve caller arguments and the exact original xrEndFrame prologue.
    stp d9, d8, [sp, #-0x70]!
    b quest_end_resume

vrx_trace_enabled:
    str x30, [sp, #32]
    adr x0, vrx_trace_property
    add x1, sp, #40
    bl vrx_property_get
    cmp w0, #1
    ldrb w8, [sp, #40]
    mov w9, #49
    ccmp w8, w9, #0, eq
    cset w0, eq
    ldr x30, [sp, #32]
    ret

vrx_trace_property: .asciz "debug.vrx.frame_trace"
vrx_trace_tag: .asciz "VrxFrameTrace"
vrx_wait_message: .asciz "xrWaitFrame result=%d shouldRender=%d"
vrx_end_message: .asciz "xrEndFrame layerCount=%u"

#ifdef VRX_TRACE_APERTURE
.org 0x200
vrx_aperture_trace:
    sub sp, sp, #144
    stp x29, x30, [sp]
    bl vrx_trace_enabled
    cbz w0, 4f
    ldr x8, [sp, #(144 + 0x80)]
    ldr x3, [sp, #(144 + 0x88)]
    cmp x8, #0
    cset w4, ne
    mov w5, #-1
    cbz x8, 5f
    ldrb w5, [x8, #0x20]
5:
    mov w0, #4
    adr x1, vrx_trace_tag
    adr x2, vrx_aperture_message
    bl vrx_android_log
4:
    ldp x29, x30, [sp], #144
    ldr x8, [sp, #0x80]
    b quest_aperture_resume

vrx_aperture_message: .asciz "xrWaitFrame apertures=%llu hasFirst=%u firstFlags=%d"
#endif

#ifdef VRX_STAGE_PREVIEW_PROPERTY
.org 0x300
vrx_stage_preview:
    and w0, w0, #1
    cbnz w0, 6f
    sub sp, sp, #112
    str x30, [sp]
    adr x0, vrx_stage_preview_property
    add x1, sp, #16
    bl vrx_property_get
    cmp w0, #1
    ldrb w8, [sp, #16]
    mov w9, #49
    ccmp w8, w9, #0, eq
    cset w0, eq
    ldr x30, [sp], #112
6:
    // Preserve the original space allocation, geometry and validity checks.
    b quest_stage_check_resume

vrx_stage_preview_property: .asciz VRX_STAGE_PREVIEW_PROPERTY
#endif
