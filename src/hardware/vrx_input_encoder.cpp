#include "vrx_input_encoder.h"
#include <cstring>

namespace vrx {
void ControllerInputEncoder::encode(unsigned channel, const VrxHandFrame& frame,
                                    ReceiverPayload& out) {
    (void)channel;
    if (!frame.generation || !frame.observation.receiver_ns ||
        frame.control_status != kOk) return;
    // The first two metadata words are the capture and processing-clock
    // timestamps observed by the stock ButtonData conversion. S1154 gives
    // one kernel-converted packet time, so do not invent a second clock.
    const uint64_t timestamp = frame.observation.receiver_ns;
    std::memcpy(out.buttons.bytes, &timestamp, sizeof(timestamp));
    std::memcpy(out.buttons.bytes + 8, &timestamp, sizeof(timestamp));
    out.have_buttons = true;
    // IMU publication is deliberately absent until the receiver has a
    // measured per-hand calibration and temperature source.
    out.have_imu = false;
}
}  // namespace vrx
