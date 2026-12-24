// Disable the stock Quest debug override `vendor.ovr.mock_iad`.
//
// The original IadSensorHandler polls this property every 100 ms through
// IadSensorHandler::getIadFromSystemProperty(). VRX reports fixed factory
// optics, so a stale debug override must not replace the 0.064 m calibration.
// Returning an empty std::optional<float> makes both the periodic reader and
// debug path retain the fixed current IAD. This also removes the otherwise
// continuous attempt to read a vendor-private property from the system_ext
// service domain.
.text
.global vrx_iad_disable_mock_override
vrx_iad_disable_mock_override:
    mov x0, xzr
    ret
