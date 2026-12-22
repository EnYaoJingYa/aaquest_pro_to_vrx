#include "vrx_calibration_reply.h"
#include <memory>

namespace vrx {
int replyCalibration(const VrxReceiver& receiver, unsigned channel, uint64_t requested_address,
                     uint8_t policy, CalibrationSource source, const VrxControllerCalibration* data,
                     const CalibrationReply& reply) {
    // Quest 2 v74 writes a zero halfword on both success and failure. The
    // serialized TrackedObject begins at the string field, not the prefix.
    CalibrationData answer{};
    int status = kUnconfirmedBinding;
    if (policy > 1 || channel > 1 || !requested_address) {
        status = kBadArgument;
    } else if (data && data->address == requested_address &&
               (source == CalibrationSource::fresh || (policy == 0 && source == CalibrationSource::cached))) {
        constexpr size_t capacity = 16384;
        auto text = std::make_unique<char[]>(capacity);
        status = vrx_controller_calibration(&receiver, channel, *data, text.get(), capacity);
        if (status == kOk) answer.payload = text.get();
    }
    reply(answer);
    return status;
}
}  // namespace vrx
