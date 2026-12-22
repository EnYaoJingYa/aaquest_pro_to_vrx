#pragma once
#include "vrx_receiver_loop.h"

namespace vrx {
// Publishes button samples from the formal receiver loop. The S1154 ring
// provides one converted receiver timestamp, not a separate capture clock;
// the IMU path remains disabled until calibration and temperature are known.
class ControllerInputEncoder final : public ReceiverEncoder {
public:
    void encode(unsigned channel, const VrxHandFrame& sample, ReceiverPayload& out) override;
};
}  // namespace vrx
