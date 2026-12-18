// Standalone host regression for production OpenXR controller callbacks.
// All state and handles are synthetic. No device, runtime, or calibration.
#include "vrx_space_bridge.h"

#include <cassert>
#include <limits>

#ifdef NDEBUG
#error Assertions required
#endif

namespace {
constexpr XrPath kLeft = 101;
constexpr XrPath kRight = 102;
int session_id;
int action_ids[5];
int float_calls;
int vector_calls;
int bool_calls;
int haptic_calls;
int fail_at = -1;
XrPath hand = kLeft;
XrResult haptic_result = XR_SUCCESS;

XrSession Session() { return reinterpret_cast<XrSession>(&session_id); }
XrAction Action(int index) { return reinterpret_cast<XrAction>(&action_ids[index]); }

int ValidateRead(XrSession session, const XrActionStateGetInfo* info) {
    assert(session == Session() && info);
    assert(info->type == XR_TYPE_ACTION_STATE_GET_INFO && info->next == nullptr);
    assert(info->subactionPath == hand);
    for (int i = 0; i != 5; ++i) {
        if (info->action == Action(i)) return i;
    }
    assert(false);
    return -1;
}

XRAPI_ATTR XrResult XRAPI_CALL FloatState(XrSession session, const XrActionStateGetInfo* info,
                                          XrActionStateFloat* state) {
    const int index = ValidateRead(session, info);
    assert(index == 0 || index == 1);
    assert(state && state->type == XR_TYPE_ACTION_STATE_FLOAT && !state->next);
    ++float_calls;
    state->currentState = index == 0 ? 0.25f : 0.75f;
    state->isActive = index == 0 ? XR_TRUE : XR_FALSE;
    state->changedSinceLastSync = XR_TRUE;
    state->lastChangeTime = 300 + index;
    return index == fail_at ? XR_ERROR_RUNTIME_FAILURE : XR_SUCCESS;
}

XRAPI_ATTR XrResult XRAPI_CALL VectorState(XrSession session, const XrActionStateGetInfo* info,
                                           XrActionStateVector2f* state) {
    assert(ValidateRead(session, info) == 2);
    assert(state && state->type == XR_TYPE_ACTION_STATE_VECTOR2F && !state->next);
    ++vector_calls;
    state->currentState = {-0.75f, 0.5f};
    state->isActive = XR_TRUE;
    state->lastChangeTime = 302;
    return fail_at == 2 ? XR_ERROR_RUNTIME_FAILURE : XR_SUCCESS;
}

XRAPI_ATTR XrResult XRAPI_CALL BoolState(XrSession session, const XrActionStateGetInfo* info,
                                         XrActionStateBoolean* state) {
    const int index = ValidateRead(session, info);
    assert(index == 3 || index == 4);
    assert(state && state->type == XR_TYPE_ACTION_STATE_BOOLEAN && !state->next);
    ++bool_calls;
    state->currentState = XR_TRUE;
    state->isActive = index == 3 ? XR_TRUE : XR_FALSE;
    state->lastChangeTime = 300 + index;
    return index == fail_at ? XR_ERROR_RUNTIME_FAILURE : XR_SUCCESS;
}

XrResult Read(const vrx::ControllerInputActions& actions, vrx::ControllerInputs& output) {
    return vrx::ReadControllerInputs(FloatState, VectorState, BoolState, Session(), hand, actions,
                                     output);
}

void CheckNoPartialFrame(const vrx::ControllerInputs& output) {
    const auto inactive = [](const auto& state) {
        assert(!state.isActive && !state.changedSinceLastSync && state.lastChangeTime == 0);
    };
    inactive(output.trigger);
    inactive(output.squeeze);
    inactive(output.thumbstick);
    inactive(output.primary_click);
    inactive(output.secondary_click);
    assert(output.trigger.currentState == 0 && output.squeeze.currentState == 0);
    assert(output.thumbstick.currentState.x == 0 && output.thumbstick.currentState.y == 0);
    assert(!output.primary_click.currentState && !output.secondary_click.currentState);
}

void CheckInputForwarding() {
    vrx::ControllerInputActions full{Action(0), Action(1), Action(2), Action(3), Action(4)};
    vrx::ControllerInputs output;
    assert(Read(full, output) == XR_SUCCESS);
    assert(float_calls == 2 && vector_calls == 1 && bool_calls == 2);
    assert(output.trigger.isActive && output.trigger.changedSinceLastSync &&
           output.trigger.currentState == 0.25f && output.trigger.lastChangeTime == 300);
    assert(!output.squeeze.isActive && output.squeeze.changedSinceLastSync &&
           output.squeeze.currentState == 0.75f && output.squeeze.lastChangeTime == 301);
    assert(output.thumbstick.isActive && output.thumbstick.currentState.x == -0.75f &&
           output.thumbstick.currentState.y == 0.5f && output.thumbstick.lastChangeTime == 302);
    assert(output.primary_click.isActive && output.primary_click.currentState &&
           output.primary_click.lastChangeTime == 303);
    assert(!output.secondary_click.isActive && output.secondary_click.currentState &&
           output.secondary_click.lastChangeTime == 304);

    hand = kRight;
    vrx::ControllerInputActions sparse{Action(0), XR_NULL_HANDLE, XR_NULL_HANDLE, Action(3),
                                       XR_NULL_HANDLE};
    assert(Read(sparse, output) == XR_SUCCESS);
    assert(float_calls == 3 && vector_calls == 1 && bool_calls == 3);
    assert(output.trigger.isActive && output.primary_click.isActive);
    assert(!output.squeeze.isActive && output.squeeze.lastChangeTime == 0);
    assert(!output.thumbstick.isActive && output.thumbstick.lastChangeTime == 0);
    assert(!output.secondary_click.isActive && output.secondary_click.lastChangeTime == 0);

    // The callback may have already populated four successful states and written
    // the fifth out-parameter before rejecting it. None should escape.
    fail_at = 4;
    assert(Read(full, output) == XR_ERROR_RUNTIME_FAILURE);
    assert(float_calls == 5 && vector_calls == 2 && bool_calls == 5);
    CheckNoPartialFrame(output);
    fail_at = -1;
    assert(Read(full, output) == XR_SUCCESS);
    assert(vrx::ReadControllerInputs(FloatState, VectorState, BoolState, Session(),
                                     XR_NULL_PATH, full, output) == XR_ERROR_VALIDATION_FAILURE);
    assert(float_calls == 7 && vector_calls == 3 && bool_calls == 7);
    CheckNoPartialFrame(output);
}

XRAPI_ATTR XrResult XRAPI_CALL Haptics(XrSession session, const XrHapticActionInfo* info,
                                       const XrHapticBaseHeader* payload) {
    assert(session == Session() && info && payload);
    assert(info->type == XR_TYPE_HAPTIC_ACTION_INFO && info->next == nullptr);
    assert(info->action == Action(1) && info->subactionPath == hand);
    assert(payload->type == XR_TYPE_HAPTIC_VIBRATION && payload->next == nullptr);
    const auto& vibration = *reinterpret_cast<const XrHapticVibration*>(payload);
    if (haptic_calls == 0) {
        assert(vibration.duration == 2000000 && vibration.frequency == 120.0f &&
               vibration.amplitude == 0.5f);
    } else {
        assert(vibration.duration == XR_MIN_HAPTIC_DURATION &&
               vibration.frequency == XR_FREQUENCY_UNSPECIFIED && vibration.amplitude == 1.0f);
    }
    ++haptic_calls;
    return haptic_result;
}

void CheckHapticForwardingAndValidation() {
    const XrHapticVibration normal{XR_TYPE_HAPTIC_VIBRATION, nullptr, 2000000, 120.0f, 0.5f};
    const auto apply = [](const auto& value) {
        return vrx::ApplyControllerHaptics(Haptics, Session(), Action(1), hand, value);
    };
    assert(apply(normal) == XR_SUCCESS);
    hand = kLeft;
    haptic_result = XR_ERROR_RUNTIME_FAILURE;
    const XrHapticVibration minimum{XR_TYPE_HAPTIC_VIBRATION, nullptr, XR_MIN_HAPTIC_DURATION,
                                    XR_FREQUENCY_UNSPECIFIED, 1.0f};
    assert(apply(minimum) == XR_ERROR_RUNTIME_FAILURE);
    const auto reject = [&normal, &apply](auto change) {
        auto copy = normal;
        change(copy);
        assert(apply(copy) == XR_ERROR_VALIDATION_FAILURE);
    };
    reject([](auto& value) { value.type = XR_TYPE_UNKNOWN; });
    reject([](auto& value) { value.duration = 0; });
    reject([](auto& value) { value.duration = -2; });
    reject([](auto& value) { value.frequency = -1.0f; });
    reject([](auto& value) { value.frequency = std::numeric_limits<float>::infinity(); });
    reject([](auto& value) { value.amplitude = -0.25f; });
    reject([](auto& value) { value.amplitude = 1.25f; });
    reject([](auto& value) { value.amplitude = std::numeric_limits<float>::quiet_NaN(); });
    assert(vrx::ApplyControllerHaptics(Haptics, Session(), Action(1), XR_NULL_PATH, normal) ==
           XR_ERROR_VALIDATION_FAILURE);
    assert(vrx::ApplyControllerHaptics(nullptr, Session(), Action(1), hand, normal) ==
           XR_ERROR_VALIDATION_FAILURE);
    assert(haptic_calls == 2);
}
}  // namespace

int main() {
    CheckInputForwarding();
    CheckHapticForwardingAndValidation();
}
