#pragma once

#include <array>
#include <cstdint>

namespace vrx {

enum class NordicControllerSlot : int32_t {
    first = 0,
    second = 1,
};

// The low and high nibbles are the two slots as reported by the Lenovo HAL.
// Pairing data is separate from the live connection state in IInputHost.
struct NordicBindingState {
    std::array<uint8_t, 2> slot_status{};
};

enum class NordicControllerHand : int32_t {
    left = 2,
    right = 4,
};

using NordicControllerAddress = std::array<uint8_t, 6>;
using NordicControllerSerial = std::array<char, 14>;

// Negative results preserve HAL failures or describe an unavailable transport.
// A successful request can still be pending; this API does not report a
// controller as connected.
int ReadNordicBindingState(NordicBindingState& output);
int RequestNordicPairing(NordicControllerSlot slot);
int CancelNordicPairing(NordicControllerSlot slot);
int UnbindNordicController(NordicControllerSlot slot);

// Uses the original controller address interface. Bytes are in the order
// returned by the HAL, and output is updated only on success.
int ReadNordicControllerAddress(NordicControllerHand hand, NordicControllerAddress& output);
// The factory command returns 13 serial characters. The last byte is a NUL.
int ReadNordicControllerSerial(NordicControllerHand hand, NordicControllerSerial& output);

}  // namespace vrx
