#pragma once

#include "vrx_controller_nordic.h"
#include "vrx_controller_ring.h"
#include <memory>

namespace vrx {
class NordicSource {
public:
    virtual ~NordicSource() = default;
    virtual void ResetCursor(unsigned hand) = 0;
    virtual int Read(unsigned hand, uint64_t now_ns, NordicImuSample& sample) = 0;
};
int OpenNordicSource(std::unique_ptr<NordicSource>& source);

// Updates both outputs only after the same original default service returns both states.
int QueryNordicSlots(NordicBindingState& stored, NordicBindingState& connected);
// True only for a successful HAL transaction with Nordic's "invalid MAC"
// response. Transport errors (including NOT_ENOUGH_DATA) remain errors.
int QueryNordicAddress(NordicControllerHand hand, NordicControllerAddress& address,
                       bool& unavailable);
int QueryNordicSerial(NordicControllerHand hand, NordicControllerSerial& serial);
int QueryNordicBattery(NordicControllerSlot slot, uint8_t& percent);

int SendNordicPulse(unsigned hand, uint64_t expected, uint32_t word);
}  // namespace vrx
