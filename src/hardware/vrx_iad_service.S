// VRX fixed-IPD adapter for the locked Quest Pro v74 IAD service.
//
// The stock Quest Pro service reads a mechanical IPD ADC and persists its
// calibration. VRX has two fixed 2280x2280 panels and a factory-calibrated
// optical center separation of 0.064 m (+/- 0.032 m in xr_device_config.json).
// This replacement constructor keeps the v74 IadSensorHandler/FMQ server but
// initializes a split-panel IadProperties and a fixed 0.064 m reading.
//
// IadProperties (24 bytes) is a HIDL union:
//   +0x00 uint8 discriminator (0 = split panel)
//   +0x04 float render fraction
//   +0x08 float minimum IAD in metres
//   +0x0c float maximum IAD in metres
//   +0x10 uint32 MIPI padding in pixels
//   +0x14 uint32 reserved
//
// The split-panel render fraction 0.5705999732f is the same value in both
// locked split-panel v74 IAD services (Quest Pro and Quest 3). VRX keeps that
// software geometry convention, reports its fixed factory IAD for both range
// endpoints, and uses zero padding because the S1154 TCL panel driver outputs
// the full 2280-pixel eye width with no hidden pixels.
//
// vtable_sub             0x3040  Pro subclass vtable / base initialization
// iad_properties_ctor    0x2c80  IadProperties constructor PLT
// operator_new_array     0x2c90  operator new[] PLT
// split_properties_setter 0x2d60 IadProperties::splitPanelIadProperties && PLT
.text
.global vrx_iad_constructor
vrx_iad_constructor:
    stp x29, x30, [sp, #-0x30]!
    str x19, [sp, #0x10]
    mov x29, sp
    mov x19, x0

    // Initialize the complete base handler before installing the vtable.
    movi v0.2d, #0000000000000000
    stur q0, [x19, #0x8]
    stur q0, [x19, #0x18]
    stur q0, [x19, #0x28]
    stur q0, [x19, #0x38]
    stur q0, [x19, #0x48]
    stur q0, [x19, #0x58]
    stur q0, [x19, #0x68]
    stur q0, [x19, #0x78]
    stur q0, [x19, #0x88]
    adrp x8, vtable_sub
    add x8, x8, :lo12:vtable_sub
    stp x8, xzr, [x19]

    // Construct an empty IadProperties union at object offset 0x7c.
    add x0, x19, #0x7c
    bl iad_properties_ctor

    // Keep the v74 handler's two-endpoint calibration array live for its
    // destructor/debug path. The fixed getter below bypasses the ADC formula,
    // so this unused calibration scratch is explicitly zero rather than a
    // fabricated mechanical-ADC response.
    mov w0, #0x10
    bl operator_new_array
    str x0, [x19, #0x98]
    stp xzr, xzr, [x0]

    // 0.064 m in IEEE-754 binary32 is 0x3d83126f.
    movz w8, #0x126f
    movk w8, #0x3d83, lsl #16
    str w8, [x19, #0xa0]
    mov w9, #-1
    str w9, [x19, #0xa4]

    // SplitPanelIadProperties: locked split-panel render fraction
    // 0.5705999732f (0x3f1212d7), fixed min/max IAD of 0.064 m, and no
    // MIPI padding because the native VRX eye width is already 2280 pixels.
    movz w10, #0x12d7
    movk w10, #0x3f12, lsl #16
    stp w10, w8, [sp, #0x18]
    stp w8, wzr, [sp, #0x20]
    add x1, sp, #0x18
    add x0, x19, #0x7c
    bl split_properties_setter

    ldr x19, [sp, #0x10]
    mov sp, x29
    ldp x29, x30, [sp], #0x30
    ret
