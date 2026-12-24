// Return std::optional<float>{0.064f}; the v74 ABI carries the float bits in
// w0 and the optional valid bit in bit 32.
.text
.global vrx_iad_getter
vrx_iad_getter:
    movz x0, #0x126f
    movk x0, #0x3d83, lsl #16
    movk x0, #1, lsl #32
    ret
