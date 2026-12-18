// Synthetic-only host tests. Tests actual recovered queue and format/time headers.
#include "vrx_meta_camera_queue.h"
#include "vrx_yuv420.h"
#include "vrx_camera_slots.h"
#include "vrx_sensor_time.h"
#include <cstdlib>
#include <iostream>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string_view>

#define REQUIRE(x) do { if (!(x)) throw std::runtime_error(#x); } while (false)

namespace vrx {
// Fake EventFlag plumbing; queue state machine is compiled from the recovered source.
MetaFmqSignal::~MetaFmqSignal() { Reset(); }
int MetaFmqSignal::Initialize(const meta::FmqConfig& config) {
    event_ = static_cast<::android::hardware::EventFlag*>(config.event_handle.fixture);
    write_notification_ = config.write_notification;
    read_notification_ = config.read_notification;
    return event_ ? event_->init_result : -EINVAL;
}
int MetaFmqSignal::Wake() {
    if (!event_) return -ENOTCONN;
    ++event_->write_calls;
    return event_->wake_result;
}
int MetaFmqSignal::WakeRead() {
    if (!event_) return -ENOTCONN;
    ++event_->read_calls;
    return event_->wake_result;
}
int MetaFmqSignal::WaitWrite(int64_t) { return event_ ? event_->wait_result : -ENOTCONN; }
void MetaFmqSignal::Reset() { event_ = nullptr; }
} // namespace vrx

namespace {
using namespace vrx;
using Signal = android::hardware::EventFlag;
struct QueueFixture {
    std::shared_ptr<MetaFrameSetQueue::Shared> frame{std::make_shared<MetaFrameSetQueue::Shared>(2)};
    std::shared_ptr<MetaFrameSetRecycleQueue::Shared> ack{std::make_shared<MetaFrameSetRecycleQueue::Shared>(2)};
    Signal out{}, in{};
    MetaCameraQueue queue;
    int released = 0;

    void Start() {
        REQUIRE(queue.Initialize({frame}, {ack}, {{&out, 0}, 1, 2},
                                 {{&in, 0}, 4, 8}) == 0);
    }
    MetaCameraQueue::Publication Pub(uint64_t id, uint32_t type = 2,
                                    MetaCameraQueue::Release release = {}) {
        MetaQueuedFrameSet wire{};
        wire.padding.fill(std::byte{0x7b});
        wire.packet_id = id;
        wire.frame_type = type;
        wire.frame_count = 1;
        wire.frames[0].camera_id = 3;
        wire.frames[0].frame_type = type;
        wire.frames[0].capture_tracking_ns = 123;
        wire.frames[1].frame_type = 4;
        if (!release) release = [&] { ++released; return 0; };
        return queue.Publish(wire, std::move(release), std::make_shared<int>(42));
    }
    void Ack(uint64_t id, uint32_t type=2, uint32_t reserved=0) {
        REQUIRE(ack->entries.size() < ack->capacity);
        ack->entries.push_back({id, type, reserved});
    }
};
void publication_wire_and_exact_release() {
    QueueFixture f; f.Start();
    REQUIRE(f.Pub(3).committed);
    REQUIRE(f.out.write_calls == 1 && f.in.read_calls == 0);
    REQUIRE(f.frame->entries.size() == 1 && f.queue.Outstanding() == 1 && f.released == 0);
    const auto& packet = f.frame->entries.front();
    REQUIRE(packet.packet_id == 3 && packet.frame_count == 1 && packet.frames[0].camera_id == 3);
    REQUIRE(packet.frames[0].capture_tracking_ns == 123 && packet.frames[1].frame_type == 0);
    REQUIRE((packet.padding == std::array<std::byte,7>{}));
    REQUIRE(f.Pub(3).status == -EALREADY);
    f.Ack(3);
    REQUIRE(f.queue.DrainReturned() == 1);
    REQUIRE(f.in.read_calls == 1 && f.queue.Outstanding() == 0 && f.released == 1);
    REQUIRE(f.Pub(3).status == -ESTALE && f.Pub(2).status == -ESTALE);
}
void stop_resume_retains_and_applies_backpressure() {
    QueueFixture f; f.Start();
    REQUIRE(f.Pub(10).committed && f.Pub(11).committed);
    f.frame->entries.clear(); // consumer read frames but still owns the buffers.
    REQUIRE(f.Pub(12).status == -EAGAIN && f.released == 0);
    f.queue.Stop();
    REQUIRE(f.queue.Outstanding() == 2 && f.Pub(12).status == -ESHUTDOWN);
    REQUIRE(f.queue.Start() == -EBUSY && f.queue.Start(1) == -EBUSY);
    REQUIRE(f.queue.Start(2) == 0 && f.Pub(12).status == -EAGAIN);
    f.Ack(11);
    REQUIRE(f.queue.DrainReturned() == 1 && f.released == 1);
    REQUIRE(f.Pub(12).committed);
    f.Ack(10); f.Ack(12);
    REQUIRE(f.queue.DrainReturned() == 2 && f.released == 3 && f.queue.Outstanding() == 0);
}
void wrong_ack_never_releases_other_lease() {
    QueueFixture f; f.Start();
    REQUIRE(f.Pub(3).committed);
    f.Ack(3, 3);
    REQUIRE(f.queue.DrainReturned() == -EPROTO && f.queue.Fault() == -EPROTO);
    REQUIRE(f.released == 0 && f.queue.Outstanding() == 1);
    REQUIRE(f.queue.Start(2) == -EPROTO);
    REQUIRE(f.queue.PeerDisconnected() == 0 && f.released == 1);
    REQUIRE(f.queue.PeerDisconnected() == 0 && f.released == 1);
}
void duplicate_and_malformed_acks_do_not_recycle() {
    QueueFixture f; f.Start();
    REQUIRE(f.Pub(1).committed && f.Pub(2).committed);
    f.Ack(1);
    REQUIRE(f.queue.DrainReturned() == 1 && f.released == 1);
    f.Ack(1);
    REQUIRE(f.queue.DrainReturned() == -EPROTO && f.released == 1 && f.queue.Outstanding() == 1);
    f.Ack(2, 2, 1);
    REQUIRE(f.queue.DrainReturned() == -EPROTO && f.released == 1 && f.queue.Outstanding() == 1);
    REQUIRE(f.queue.PeerDisconnected() == 0 && f.released == 2);
}
void notification_failure_preserves_committed_ownership() {
    QueueFixture f; f.Start();
    f.out.wake_result = -EIO;
    const auto outcome = f.Pub(1);
    REQUIRE(outcome.status == -EIO && outcome.committed);
    REQUIRE(f.released == 0 && f.queue.Outstanding() == 1);
    REQUIRE(f.queue.Start(1) == -EIO);
    REQUIRE(f.queue.PeerDisconnected() == 0 && f.released == 1);
}
void forward_full_and_release_throw() {
    QueueFixture f; f.Start();
    f.frame->entries.resize(2);
    const auto refused = f.Pub(1);
    REQUIRE(refused.status == -EAGAIN && !refused.committed && f.queue.Outstanding() == 0);
    f.frame->entries.clear();
    REQUIRE(f.Pub(1, 2, []() -> int { throw std::runtime_error("synthetic release exception"); }).committed);
    f.Ack(1);
    REQUIRE(f.queue.DrainReturned() == -EFAULT && f.queue.Fault() == -EFAULT);
    REQUIRE(f.queue.Outstanding() == 0);
}
void return_callback_runs_outside_mutex() {
    QueueFixture f; f.Start();
    size_t during_release = 0;
    REQUIRE(f.Pub(1, 2, [&] { during_release = f.queue.Outstanding(); return 0; }).committed);
    f.Ack(1);
    REQUIRE(f.queue.DrainReturned() == 1 && during_release == 1 && f.queue.Outstanding() == 0);
}

struct Image {
    enum Layout { planar, cb_first, cr_first };
    static constexpr uint32_t width=10, height=18;
    static constexpr uint8_t pad=0xa5;
    std::array<uint8_t,512> bytes{};
    Layout layout;
    const uint32_t ys, cs, cb_offset, cr_offset, c_step;
    Image(Layout kind, bool dest) : layout(kind), ys(dest?12u:14u),
        cs(kind==planar?(dest?8u:6u):(dest?12u:14u)),
        cb_offset(kind==cr_first?289u:288u), cr_offset(kind==planar?392u:(kind==cr_first?288u:289u)),
        c_step(kind==planar?1u:2u) { bytes.fill(pad); }
    VrxYuv420 view() {
        return {bytes.data(),bytes.data()+cb_offset,bytes.data()+cr_offset,ys,cs,c_step,width,height,bytes.size()};
    }
    // Independently enumerate logical pixels; the expected destination includes padding.
    void fill(unsigned eye) {
        for (uint32_t y=0;y<height;++y) for (uint32_t x=0;x<width;++x)
            bytes[ys*y+x]=static_cast<uint8_t>((17u*eye+11u*y+3u*x)%127u);
        for (uint32_t y=0;y<height/2;++y) for (uint32_t x=0;x<width/2;++x) {
            bytes[cb_offset+cs*y+c_step*x]=static_cast<uint8_t>(20u+eye+3u*y+x);
            bytes[cr_offset+cs*y+c_step*x]=static_cast<uint8_t>(100u+eye+3u*y+x);
        }
    }
};
void color_all_layout_pairs_and_padding() {
    for (const auto slo : {Image::planar,Image::cb_first,Image::cr_first})
    for (const auto dlo : {Image::planar,Image::cb_first,Image::cr_first}) {
        Image ls{slo,false}, rs{slo,false}, ldst{dlo,true}, rdst{dlo,true},
              lexp{dlo,true}, rexp{dlo,true};
        ls.fill(0); rs.fill(1); lexp.fill(0); rexp.fill(1);
        VrxYuv420 src[]{ls.view(),rs.view()},dst[]{ldst.view(),rdst.view()};
        const auto lsrc_before=ls.bytes, rsrc_before=rs.bytes;
        REQUIRE(CopyYuvStereo(src,dst)==0 && ldst.bytes==lexp.bytes && rdst.bytes==rexp.bytes);
        ldst.bytes.fill(Image::pad); rdst.bytes.fill(Image::pad);
        REQUIRE(CopyYuvStereoParallel(src,dst)==0 && ldst.bytes==lexp.bytes && rdst.bytes==rexp.bytes);
        REQUIRE(ls.bytes==lsrc_before && rs.bytes==rsrc_before);
    }
}
void invalid_second_eye_no_partial_write() {
    Image ls{Image::planar,false}, rs{Image::cr_first,false},
          ldst{Image::cb_first,true}, rdst{Image::planar,true};
    ls.fill(0); rs.fill(1);
    const auto left_before=ldst.bytes,right_before=rdst.bytes;
    VrxYuv420 src[]{ls.view(),rs.view()},dst[]{ldst.view(),rdst.view()};
    dst[1].allocation=50;
    REQUIRE(CopyYuvStereo(src,dst)==-ERANGE && CopyYuvStereoParallel(src,dst)==-ERANGE);
    REQUIRE(ldst.bytes==left_before && rdst.bytes==right_before);
    dst[1]=rdst.view();
    dst[1].cb=dst[1].cr;
    REQUIRE(CopyYuvStereo(src,dst)==-EPROTO && ldst.bytes==left_before);
    dst[1]=src[1];
    REQUIRE(CopyYuvStereo(src,dst)==-EINVAL && ldst.bytes==left_before);
}
void timestamp_alignment_rejects_wrong_epoch_or_future() {
    SensorClockOffset first{};
    REQUIRE(GetSensorClockOffset(1000,5100,1200,first)==0);
    REQUIRE(first.lower_ns==3900 && first.upper_ns==4100);
    REQUIRE(GetSensorClockOffset(1000,5100,51001,first)==-EAGAIN);
    SensorBootClock clock;
    uint64_t mapped=42;
    REQUIRE(clock.ToMonotonic(7000,mapped)==-ENODATA && mapped==42);
    REQUIRE(clock.Observe(5100,1200,first)==0);
    REQUIRE(clock.Observe(5300,1400,{3950,4050})==0);
    REQUIRE(clock.ToMonotonic(6000,mapped)==0 && mapped==2000);
    REQUIRE(clock.Observe(8800,1500,{7200,7300})==0);
    REQUIRE(clock.DiscardThrough()==8800);
    REQUIRE(clock.ToMonotonic(8800,mapped)==-ESTALE && mapped==2000);
    REQUIRE(clock.ToMonotonic(9200,mapped)==0 && mapped==1950);
    REQUIRE(clock.Observe(8700,1499,{3900,4100})==-ESTALE);
    REQUIRE(AlignCameraCaptureTime(1500,1600,50,mapped)==0 && mapped==1550);
    REQUIRE(AlignCameraCaptureTime(1500,1600,-50,mapped)==0 && mapped==1450);
    REQUIRE(AlignCameraCaptureTime(1500,1600,101,mapped)==-ESTALE && mapped==1450);
    REQUIRE(AlignCameraCaptureTime(1500,1600,std::numeric_limits<int64_t>::min(),mapped)==-ESTALE);
    REQUIRE(MetaTrackingTimeFromHostCapture(1700,1600,mapped)==-ESTALE);
}
void mono_slot_and_pair_contract() {
    REQUIRE(VrxSlotMask("unknown")==0 && VrxSlotMask("object")==2 && VrxSlotMask("hand")==5);
    REQUIRE(VrxSlotForFrame(5,8)==0 && VrxSlotForFrame(5,10)==2 && VrxSlotForFrame(5,9)==-1);
    REQUIRE(VrxSlotForFrame(7,-1)==-1 && VrxExposureSlot(7,0,true)==1);
    REQUIRE(VrxMrPairAllowed(100000,119999,120000,50,120000,50));
    REQUIRE(!VrxMrPairAllowed(100000,120001,120000,50,120000,50));
    REQUIRE(!VrxMrPairAllowed(100000,100000,309344,98,120000,50));
    REQUIRE(!VrxMrPairAllowed(0,100000,120000,50,120000,50));
}
}

int main() {
    const std::pair<std::string_view,void(*)()> cases[] = {
        {"publication_wire_and_exact_release",publication_wire_and_exact_release},
        {"stop_resume_retains_and_applies_backpressure",stop_resume_retains_and_applies_backpressure},
        {"wrong_ack_never_releases_other_lease",wrong_ack_never_releases_other_lease},
        {"duplicate_and_malformed_acks_do_not_recycle",duplicate_and_malformed_acks_do_not_recycle},
        {"notification_failure_preserves_committed_ownership",notification_failure_preserves_committed_ownership},
        {"forward_full_and_release_throw",forward_full_and_release_throw},
        {"return_callback_runs_outside_mutex",return_callback_runs_outside_mutex},
        {"color_all_layout_pairs_and_padding",color_all_layout_pairs_and_padding},
        {"invalid_second_eye_no_partial_write",invalid_second_eye_no_partial_write},
        {"timestamp_alignment_rejects_wrong_epoch_or_future",timestamp_alignment_rejects_wrong_epoch_or_future},
        {"mono_slot_and_pair_contract",mono_slot_and_pair_contract},
    };
    unsigned failed=0;
    for (const auto& [name, test] : cases) {
        try { test(); std::cout<<"PASS "<<name<<'\n'; }
        catch (const std::exception& e) { ++failed; std::cerr<<"FAIL "<<name<<": "<<e.what()<<'\n'; }
    }
    return failed ? EXIT_FAILURE : EXIT_SUCCESS;
}
