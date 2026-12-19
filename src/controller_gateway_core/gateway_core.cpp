#include <cerrno>
#ifdef _WIN32
#ifndef EPROTO
#define EPROTO 71
#endif
#ifndef ENODATA
#define ENODATA 61
#endif
#ifndef ESTALE
#define ESTALE 116
#endif
#ifndef EBADMSG
#define EBADMSG 74
#endif
#endif
#include "gateway_core.h"
#include "vrx_controller_battery_reply.h"
#include "vrx_controller_selection.h"

int gateway_core_align(const vrx::HeadPose3D& quest, const vrx::HeadPose3D& lenovo,
    const vrx::HeadPose3D& body, vrx::HeadPose3D& output, std::array<float,4>& rotation) {
    return vrx::AlignControllerBodyToQuest(quest,lenovo,body,output,rotation);
}
int gateway_core_predict(const vrx::HeadPose3D& prior, uint64_t prior_ns, const vrx::HeadPose3D& current,
    uint64_t current_ns, uint64_t target_ns, vrx::HeadPose3D& output) {
    return vrx::PredictHeadPose(prior,prior_ns,current,current_ns,target_ns,output);
}
int gateway_core_battery(int transport, int32_t level, uint8_t& output) {
    return vrx::DecodeNordicBatteryReply(transport,level,output);
}
int gateway_core_profile_hand(const std::array<uint64_t,2>& connected, bool refreshing,
    uint64_t address, bool cms, uint8_t policy) {
    return vrx::ProfileHand(connected,refreshing,address,cms,policy);
}
int gateway_core_haptic_decode(double seconds, const uint8_t* samples, size_t count,
    bool flag, vrx::ControllerHapticPulse& output) {
    return vrx::DecodeQuestBufferedHaptic(seconds,samples,count,flag,output);
}
int gateway_core_apply(const std::array<uint8_t,184>& bytes, vrx::GatewayButtonState& output) {
    vrx::ControllerGatewayEvent event;
    const int result=vrx::DecodeControllerGatewayEvent(bytes,event);
    return result ? result : vrx::ApplyControllerGatewayEvent(event,output);
}
int gateway_core_clock(uint64_t stamp, int64_t offset, uint64_t& output) {
    const auto converted=vrx::QvrTimestampToMonotonic(stamp,offset);
    if (!converted) return -ERANGE;
    output=*converted;
    return 0;
}
