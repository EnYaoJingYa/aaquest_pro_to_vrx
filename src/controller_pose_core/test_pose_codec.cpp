// Synthetic data only. No device, images, identity, calibration or transport.
#include <cerrno>
// MSVC lacks these Linux errno names; aliases only support this host fixture.
#ifdef _WIN32
#ifndef EPROTO
#define EPROTO 71
#endif
#ifndef ENODATA
#define ENODATA 61
#endif
#endif
#include "vrx_controller_pose_input.h"
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <limits>
using namespace vrx;
using Packet = std::array<uint8_t, 184>;
static int checks = 0;
static void check(bool ok) { ++checks; if (!ok) { std::fprintf(stderr, "FAIL check %d\n", checks); std::abort(); } }
static Packet valid_packet(unsigned hand=0) {
    Packet p{};
    WriteLittle<uint32_t>(p.data(),0,0x5658504fu);
    WriteLittle<uint16_t>(p.data(),4,5);
    WriteLittle<uint16_t>(p.data(),6,1);
    p[8]=static_cast<uint8_t>(hand); p[9]=1;
    WriteLittle<uint32_t>(p.data(),12,17);
    WriteLittle<int64_t>(p.data(),16,1000000000);
    WriteLittle<int64_t>(p.data(),24,945300000);
    WriteLittle<float>(p.data(),32,0.9f);
    WriteLittle<uint32_t>(p.data(),36,1);
    WriteLittle<uint64_t>(p.data(),40,7);
    for (size_t off : {48u,76u,128u}) WriteLittle<float>(p.data(),off+12,1.0f);
    WriteLittle<float>(p.data(),64,1.0f); // Grip differs deliberately from body.
    WriteLittle<float>(p.data(),144,3.0f);
    return p;
}
int main() {
    ControllerGatewayPose pose;
    auto p=valid_packet();
    check(DecodeControllerGatewayPose(p,pose)==0); // Historical 54.7 ms path.
    check(pose.body.position[0]==3.0f && pose.grip.position[0]==1.0f);
    check(pose.epoch==7 && pose.sequence==17 && pose.hand==0);
    p=valid_packet(1); check(DecodeControllerGatewayPose(p,pose)==0 && pose.hand==1);
    p=valid_packet(2); check(DecodeControllerGatewayPose(p,pose)==-EINVAL);
    p=valid_packet(); WriteLittle<int64_t>(p.data(),24,920000000); check(DecodeControllerGatewayPose(p,pose)==0);
    WriteLittle<int64_t>(p.data(),24,919999999); check(DecodeControllerGatewayPose(p,pose)==-ENODATA && pose.epoch==0);
    p=valid_packet(); WriteLittle<int64_t>(p.data(),24,1000000001); check(DecodeControllerGatewayPose(p,pose)==-ENODATA);
    p=valid_packet(); WriteLittle<uint64_t>(p.data(),40,0); check(DecodeControllerGatewayPose(p,pose)==-ENODATA);
    p=valid_packet(); WriteLittle<uint32_t>(p.data(),36,0); check(DecodeControllerGatewayPose(p,pose)==-ENODATA);
    p=valid_packet(); WriteLittle<float>(p.data(),140,0.2f); check(DecodeControllerGatewayPose(p,pose)==-ENODATA);
    p=valid_packet(); WriteLittle<float>(p.data(),104,std::numeric_limits<float>::quiet_NaN()); check(DecodeControllerGatewayPose(p,pose)==-ENODATA);
    p=valid_packet(); WriteLittle<float>(p.data(),32,0.0f); check(DecodeControllerGatewayPose(p,pose)==-ENODATA);
    p=valid_packet(); WriteLittle<float>(p.data(),32,1.01f); check(DecodeControllerGatewayPose(p,pose)==-ENODATA);
    p=valid_packet(); WriteLittle<uint32_t>(p.data(),156,1); check(DecodeControllerGatewayPose(p,pose)==-EPROTO);
    p=valid_packet(); WriteLittle<uint16_t>(p.data(),4,4); check(DecodeControllerGatewayPose(p,pose)==-EPROTO);
    p=valid_packet(); WriteLittle<uint16_t>(p.data(),6,2); p[9]=0; check(DecodeControllerGatewayPose(p,pose)==-ECANCELED);
    p=valid_packet(); check(DecodeControllerGatewayPose(p,pose)==0);
    ControllerPoseInput encoded;
    const std::array<float,3> lv{1,2,3},av{4,5,6},la{7,8,9},aa{10,11,12};
    check(EncodeControllerBodyPose(0x1010,123,pose.body,lv,av,la,aa,0.9f,encoded)==0);
    check(encoded.status()[0]==2 && encoded.status()[1]==2 && bool(encoded));
    check(ReadLittle<float>(encoded.bytes.data(),0x28)==3.0f); // Body, not pre-offset grip.
    check(ReadLittle<float>(encoded.bytes.data(),0x34)==4.0f);
    check(ReadLittle<float>(encoded.bytes.data(),0x40)==1.0f);
    check(ReadLittle<float>(encoded.bytes.data(),0x4c)==10.0f);
    check(ReadLittle<float>(encoded.bytes.data(),0x58)==7.0f);
    check(ReadLittle<float>(encoded.bytes.data(),0x80)==0.9f && encoded.bytes[0x64]==1);
    check(EncodeControllerBodyPose(0,123,pose.body,lv,av,la,aa,0.9f,encoded)==-EINVAL && !encoded);
    check(EncodeControllerBodyPose(0x1010,0,pose.body,lv,av,la,aa,0.9f,encoded)==-EINVAL);
    check(EncodeControllerBodyPose(0x1010,123,pose.body,lv,av,la,aa,2,encoded)==-EINVAL);
    std::array<uint8_t,32> haptic{}; ControllerHapticCommand command{1,22,1000000,120,0.5f};
    check(EncodeControllerHapticCommand(command,haptic)==0 && haptic[8]==1);
    check(ReadLittle<uint32_t>(haptic.data(),12)==22 && ReadLittle<float>(haptic.data(),28)==0.5f);
    command.amplitude=2; check(EncodeControllerHapticCommand(command,haptic)==-EINVAL && haptic[0]==0);
    command.amplitude=0.5f; command.duration_ns=0; check(EncodeControllerHapticCommand(command,haptic)==-EINVAL);
    ControllerGatewayEvent event;
    p=valid_packet(); WriteLittle<uint16_t>(p.data(),6,4); WriteLittle<int32_t>(p.data(),24,17); WriteLittle<int32_t>(p.data(),28,1); WriteLittle<float>(p.data(),32,1); WriteLittle<float>(p.data(),36,0);
    check(DecodeControllerGatewayEvent(p,event)==0 && event.identifier==17);
    WriteLittle<float>(p.data(),32,0.5f); check(DecodeControllerGatewayEvent(p,event)==-EPROTO && event.sequence==0);
    WriteLittle<int32_t>(p.data(),24,999); check(DecodeControllerGatewayEvent(p,event)==-ENODATA);
    std::printf("PASS %d synthetic controller codec checks\n",checks); return 0;
}
