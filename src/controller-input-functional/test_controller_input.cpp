// Test actual historical controller code using only invented addresses and times.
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
#include "vrx_controller_gateway_buttons.h"
#include <cstdio>
#include <cstdlib>
#include <limits>

using namespace vrx;
using Wire = std::array<uint8_t,184>;
static int checks;
static void require(bool ok, const char* test) {
    ++checks;
    if (!ok) { std::fprintf(stderr,"FAIL %s\n",test); std::abort(); }
}
static Wire wire(unsigned hand,int id,int component,float val,float y,int64_t timestamp) {
    Wire p{};
    WriteLittle<uint32_t>(p.data(),0,0x5658504fu);
    WriteLittle<uint16_t>(p.data(),4,5);
    WriteLittle<uint16_t>(p.data(),6,4);
    p[8]=static_cast<uint8_t>(hand); p[9]=1;
    WriteLittle<uint32_t>(p.data(),12,17);
    WriteLittle<int64_t>(p.data(),16,timestamp);
    WriteLittle<int32_t>(p.data(),24,id);
    WriteLittle<int32_t>(p.data(),28,component);
    WriteLittle<float>(p.data(),32,val);
    WriteLittle<float>(p.data(),36,y);
    return p;
}
// The test owns per-hand state. It does not claim to execute production routing.
static int deliver(const Wire& p,std::array<GatewayButtonState,2>& hands) {
    ControllerGatewayEvent event;
    const auto error=DecodeControllerGatewayEvent(p,event);
    return error ? error : ApplyControllerGatewayEvent(event,hands.at(event.hand));
}
static bool state_equal(const GatewayButtonState& a,const GatewayButtonState& b) {
    return a.controls==b.controls && a.address==b.address && a.last_event_ns==b.last_event_ns;
}
static bool all_equal(const std::array<GatewayButtonState,2>& a,const std::array<GatewayButtonState,2>& b) {
    return state_equal(a[0],b[0]) && state_equal(a[1],b[1]);
}
static void apply_gateway_checks() {
    std::array<GatewayButtonState,2> hands{};
    hands[0].address=0x10; hands[1].address=0x20;
    const auto send=[&](unsigned hand,int id,int component,float val,float y,int64_t stamp){return deliver(wire(hand,id,component,val,y,stamp),hands);};
    require(send(0,19,1,1,0,100)==0 && hands[0].controls.clicks==4 && hands[1].controls.clicks==0,"left X only");
    require(send(1,17,1,1,0,90)==0 && hands[1].controls.clicks==4,"right A accepted on its own clock");
    require(send(0,20,1,1,0,101)==0 && hands[0].controls.clicks==12,"left Y combines with X");
    require(send(1,18,1,1,0,91)==0 && hands[1].controls.clicks==12,"right B combines with A");
    require(send(0,19,1,0,0,102)==0 && hands[0].controls.clicks==8 && hands[1].controls.clicks==12,"release confined to left");
    require(send(1,17,2,1,0,92)==0 && hands[1].controls.touches==4 && hands[1].controls.touches_alt==4,"A touch mirrors without click change");
    require(send(0,4,2,1,0,103)==0 && hands[0].controls.touches==16 && hands[0].controls.touches_alt==16,"left trigger touch");
    require(send(0,29,1,1,0,104)==0 && hands[0].controls.clicks==9,"left menu");
    require(send(1,8,1,1,0,93)==0 && hands[1].controls.clicks==13,"right system");
    require(send(0,2,5,-1,1,105)==0 && hands[0].controls.x==-1 && hands[0].controls.y==1 && hands[1].controls.x==0,"left edge X/Y");
    require(send(1,2,5,0.25f,-0.75f,94)==0 && hands[1].controls.x==0.25f && hands[1].controls.y==-0.75f,"right independent axes");
    require(send(1,2,1,1,0,95)==0 && (hands[1].controls.clicks&32)==32,"right stick click");
    require(send(0,4,4,0.75f,0,106)==0 && hands[0].controls.trigger==0.75f,"left analog trigger");
    require(send(0,33,4,0.5f,0,107)==0 && hands[0].controls.squeeze==0.5f,"left analog grip");
    require(send(1,4,4,-0.1f,0,96)==0 && hands[1].controls.trigger==0,"negative relaxed raw clamps to zero");
    require(send(1,33,4,1.2f,0,97)==0 && hands[1].controls.squeeze==1,"high analog clamps to one");
    const auto before=hands;
    require(send(0,17,1,1,0,108)==-EINVAL && all_equal(before,hands),"left rejects right A mapping atomically");
    require(send(1,20,2,1,0,98)==-EINVAL && all_equal(before,hands),"right rejects left Y mapping atomically");
    require(send(0,20,1,0,0,106)==-EINVAL && all_equal(before,hands),"delayed release must not change current state");
    require(send(0,2,5,1.001f,0,109)==-ERANGE && all_equal(before,hands),"X exceeds range");
    require(send(1,2,5,0,-1.001f,99)==-ERANGE && all_equal(before,hands),"Y exceeds range");
    require(send(0,2,5,std::numeric_limits<float>::quiet_NaN(),0,110)==-ENODATA && all_equal(before,hands),"nonfinite wire X rejected before mapping");
    require(send(0,2,5,0,std::numeric_limits<float>::infinity(),111)==-ENODATA && all_equal(before,hands),"nonfinite wire Y rejected before mapping");
    require(send(2,2,5,0,0,112)==-EPROTO && all_equal(before,hands),"unknown hand cannot reach state");
    require(send(1,17,1,0.5f,0,100)==-EPROTO && all_equal(before,hands),"fractional digital value rejected");
    auto invalid=wire(0,2,5,0,0,120); WriteLittle<uint32_t>(invalid.data(),12,0);
    require(deliver(invalid,hands)==-ENODATA && all_equal(before,hands),"zero sequence rejected");
    require(send(0,20,1,0,0,107)==0 && hands[0].controls.clicks==1,"same stamp is not a stale stamp");
}
static void raw_nordic_checks() {
    NordicImuSample s{};
    s.buttons=2;s.touches=1;s.stick_x=0;s.stick_y=15;s.squeeze=7;s.trigger=11;
    ControllerImuPacket imu{};
    imu.address=0x10;imu.tracking_ns=8;imu.processing_ns=9;imu.arrival_ns=10;
    ControllerButtonPacket out{};
    require(EncodeButtons(s,0,imu,out)==0 && out.controls.clicks==4 && out.controls.touches==8,"raw left X and Y-touch bits");
    require(out.controls.x==-1 && out.controls.y==1 && out.controls.squeeze==0.3f && out.controls.trigger==0,"raw endpoints and pressure polarity");
    require(out.address==0x10 && out.tracking_ns==8 && out.processing_ns==9 && out.arrival_ns==10,"raw packet preserves timestamps");
    require(EncodeButtons(s,1,imu,out)==0 && out.controls.clicks==8 && out.controls.touches==4,"same raw bits remap on right hand");
    s.stick_x=7.5f;s.stick_y=7.5f;
    require(EncodeButtons(s,0,imu,out)==0 && out.controls.x==0 && out.controls.y==0,"raw centered stick dead zone");
    s.stick_x=-0.1f;
    require(EncodeButtons(s,0,imu,out)==-EBADMSG,"raw out of range");
    s.stick_x=0;s.stick_y=std::numeric_limits<float>::quiet_NaN();
    require(EncodeButtons(s,0,imu,out)==-EBADMSG,"raw NaN axis rejected");
    s.stick_y=0;
    require(EncodeButtons(s,2,imu,out)==-EBADMSG,"raw invalid hand");
}
static void ring_checks() {
    alignas(8) static std::array<int32_t,NordicCursor::bytes/4> memory{};
    auto* bytes=reinterpret_cast<uint8_t*>(memory.data());
    NordicCursor left,right;
    NordicImuSample result{},sample{};
    sample.rotation_xyzw={0,0,0,1};
    const auto publish=[&](unsigned hand,int slot,uint64_t stamp,uint32_t buttons){
        sample.stamp_ns=stamp;sample.buttons=buttons;
        std::memcpy(bytes+8+(hand*NordicCursor::capacity+slot)*NordicCursor::stride,&sample,sizeof(sample));
        memory[hand]=slot;
    };
    const auto read=[&](NordicCursor& cursor,unsigned hand,uint64_t now){return cursor.Read(bytes,memory.size()*sizeof(int32_t),hand,now,result);};
    publish(0,999,300,2);publish(1,12,500,4);
    require(read(left,0,1000)==0 && read(right,1,1000)==0,"opening consumes neither hand's buffered sample");
    publish(1,13,600,8);
    require(read(left,0,1010)==0 && read(right,1,1010)==1 && result.stamp_ns==600 && result.buttons==8,"new right publication stays right");
    publish(0,0,400,1);
    require(read(left,0,1020)==1 && result.stamp_ns==400 && result.buttons==1,"left cursor wraps from 999 to 0");
    require(read(left,0,1030)==0,"same cursor slot not replayed");
    publish(0,1,400,2);
    require(read(left,0,1040)==-ESTALE,"same stamp in new slot rejected");
    memory[0]=-1;
    require(read(left,0,1050)==-ENOTCONN,"disconnect resets left cursor");
    publish(0,2,1,2);
    require(read(left,0,1060)==0 && read(right,1,1060)==0,"reconnect synchronizes without replay; right unchanged");
    publish(0,3,2,4);
    require(read(left,0,1070)==1 && result.stamp_ns==2,"fresh stream can begin a new stamp epoch");
    publish(0,4,3,1);
    require(read(left,0,250001071)==0,"consumer gap over 250 ms does not replay old ring entry");
    publish(0,5,4,1);
    require(read(left,0,250001081)==1 && result.stamp_ns==4,"stream resumes on genuinely new entry");
    memory[1]=NordicCursor::capacity;
    require(read(right,1,250001081)==-EPROTO,"invalid publisher index rejected");
}
int main() {
    apply_gateway_checks();raw_nordic_checks();ring_checks();
    std::printf("PASS %d synthetic production controller input checks\n",checks);
    return 0;
}
