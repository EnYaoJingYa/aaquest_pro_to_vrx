// Run the actual production headers on Android/AArch64 without a device.
// Compile twice to keep the two partition ABIs independent.
#ifdef SYSTEM_EXT
#include "../../src/system_ext/controller/gateway_native/vrx_controller_head_alignment.h"
#include "../../src/system_ext/controller/vendor_protocol/vrx_controller_qvr_protocol.h"
#include "vrx_controller_gateway_buttons.h"
#include "vrx_controller_paired.h"
#include "vrx_controller_pose_input.h"
#else
#include "../../src/odm/vrx_controller_head_alignment.h"
#include "vrx_factory_head.inc"
#endif

using vrx::HeadPose3D;
static_assert(sizeof(HeadPose3D) == 7 * sizeof(float));

extern "C" int probe(HeadPose3D* poses, uint64_t t0, uint64_t t1, uint64_t target,
                     uint64_t* anchor, uint64_t flags) {
#ifndef SYSTEM_EXT
    if (flags & (1ULL << 44)) {
        // The test sets the measurement time separately from the head
        // target. Exercise the actual fixed-length request and reply.
        using namespace vrx::qvr;
        const uint64_t measurement = flags & ((1ULL << 44) - 1);
        SampleRequest req{};
        auto bytes = Encode(SampleRequest{7, int64_t(target), int64_t(measurement)});
        if (Parse(bytes, req) || req.measurement_ns != int64_t(measurement)) return 1;
        bytes[4] = 1;
        SampleRequest old{};
        if (!Parse(bytes, old)) return 2;
        vrx::QvrHeadHistory history;
        if (history.Push(poses[0], t0, 1.f, 4) || history.Push(poses[1], t1, 1.f, 4)) return 3;
        SampleResponse out{}, decoded{};
        out.sequence = req.sequence;
        out.target_ns = req.target_ns;
        unsigned depth = 0;
        int rc = history.Resolve(req.target_ns, t1, kFactoryHeadCalibration, out, depth,
                                 req.measurement_ns);
        if (rc) return rc;
        if (Parse(Encode(out), decoded) || !ValidSample(decoded, 7, target, measurement) ||
            ValidSample(decoded, 7, target, measurement - 1)) return 4;
        poses[3] = {decoded.rotation, decoded.publish_delta};
        *anchor = decoded.measurement_ns;
        return 0;
    }
    if (flags & (1ULL << 42)) {
        vrx::QvrHeadHistory samples;
        vrx::qvr::SampleResponse out{};
        unsigned depth = 0;
        const uint64_t newest = t1 + 1'095'052;
        if (samples.Push(poses[0], t0, .8f, 4) ||
            samples.Push(poses[1], t1, .9f, 4) ||
            samples.Push(poses[2], newest, 1.f, 4)) return 1;
        const int rc = samples.Resolve(target, newest, kFactoryHeadCalibration, out, depth);
        if (rc) return rc;
        if (depth != 1 || out.quality != .8f || out.tracking_state != 4) return 2;
        poses[3] = {out.rotation, out.position};
        *anchor = out.captured_ns;
        return 0;
    }
    if (flags & (1ULL << 43)) {
        vrx::QvrHeadHistory samples;
        vrx::qvr::SampleResponse out{};
        unsigned depth = 0;
        constexpr uint64_t ms = 1'000'000;
        auto query = [&](uint64_t at, uint64_t now) {
            return samples.Resolve(at, now, kFactoryHeadCalibration, out, depth);
        };
        for (int i = 0; i < 40; ++i)
            if (samples.Push(poses[0], t0 + i * ms, 1.f, 4)) return 1;
        const uint64_t last = t0 + 39 * ms, first = t0 + 8 * ms;
        if (query(first, last) || out.captured_ns != int64_t(first) || depth != 31) return 2;
        if (query(first - 1, last) != -ESTALE) return 3;
        if (query(last, last) || depth || out.captured_ns != int64_t(last)) return 4;
        if (query(last + ms, last) || out.captured_ns != int64_t(last)) return 5;
        if (query(last, last + 101 * ms) != -ESTALE) return 6;
        if (query(last + 101 * ms, last) != -ESTALE) return 7;
        const uint64_t resumed = last + 101 * ms;
        if (samples.Push(poses[0], resumed, 1.f, 4) || query(last, resumed) != -ESTALE) return 8;
        if (samples.Push(poses[0], last, 1.f, 4) != -ESTALE || samples.Latest()) return 9;
        for (int fault = 0; fault < 3; ++fault) {
            if (samples.Push(poses[0], last, 1.f, 4)) return 10;
            if (fault == 0) samples.Clear();
            if (fault == 1 && samples.Push(poses[0], last + ms, 1.f, 0) != -ENODATA) return 11;
            if (fault == 2 && samples.Push(poses[0], last + ms, 0.f, 4) != -ENODATA) return 12;
            if (query(last, last + ms) != -ENODATA) return 13;
        }
        return 0;
    }
    if (flags & (1ULL << 41)) {
        vrx::QvrProgress gate{};
        constexpr uint64_t second = 1000000000;
        for (unsigned i = 1; i <= 12; ++i)
            if (gate.Check(i * second, i * second, i)) return 1;
        if (gate.Check(20*second, 12*second, 12)) return 2;
        if (gate.Check(21*second, 21*second, 0)) return 3;
        // A gap during sleep restarts the timer. A progressing but invalid
        // head sample is represented by zero at the producer boundary.
        for (unsigned i = 26; i < 32; ++i)
            if (gate.Check(i*second, i*second, 0)) return 4;
        if (!gate.Check(32*second, 32*second, 0)) return 5;
        for (unsigned i = 33; i <= 41; ++i)
            if (gate.Check(i*second, i*second, 0)) return 6;
        return 0;
    }
#endif
#ifdef SYSTEM_EXT
    if (flags & (1ULL << 44)) {
        vrx::ControllerGatewayPose sample{};
        sample.body = {poses[0].rotation, poses[0].position};
        sample.grip = {poses[1].rotation, poses[1].position};
        sample.aim = {poses[2].rotation, poses[2].position};
        vrx::RemoveSctrlPublication(sample, poses[3].position);
        const auto& point = t0 == 1 ? sample.grip : t0 == 2 ? sample.aim : sample.body;
        poses[3] = {point.orientation, point.position};
        return 0;
    }
    if (flags & (1ULL << 40)) {
        std::array<float, 4> rotation{};
        int rc = vrx::RegisterControllerSample(poses[0], poses[1], poses[2], target, t1,
                                                poses[3], rotation);
        if (rc) return rc;
        poses[3] = vrx::RegisteredPoint(poses[2], poses[4], poses[3], rotation);
        return 0;
    }
    if (flags & (1ULL << 39)) {
        vrx::RegistrationContinuity state;
        HeadPose3D a{}, b{};
        const auto identity = a.rotation;
        if (state.Jumped(a,b,identity,1)) return 1;
        a.position[1] = b.position[1] = .3f;
        a.rotation = b.rotation = {0,1,0,0};
        if (state.Jumped(a,b,identity,2)) return 2;
        b.rotation[1] = -1;
        if (state.Jumped(a,b,identity,3)) return 3;
        a.position[1] += .25f;
        if (!state.Jumped(a,b,identity,4) || state.Jumped(a,b,identity,5)) return 4;
        a.rotation = identity;
        if (!state.Jumped(a,b,b.rotation,6)) return 5;
        return 0;
    }
    if (flags & (1ULL << 38)) {
        vrx::TrackingSession session;
        constexpr uint64_t first = 1ULL << 32;
        if (session.Changed(first) || session.Changed(first)) return 1;
        if (!session.Changed(first + 2) || session.Changed(first + 2)) return 2;
        if (!session.Changed(0) || session.Changed(0) || session.Changed(first + 4)) return 3;
        if (!session.Changed(first + 6)) return 4;
        return 0;
    }
    if (flags & (1ULL << 37)) {
        poses[3] = poses[0];
        return vrx::ControllerAtDelivery(poses[3], poses[1].position, poses[2].position,
                                         target, t1) ? 0 : -1;
    }
    if (flags & (1ULL << 36)) {
        // Paired 7-float records: body followed by relative times (us) and velocity.
        vrx::ControllerAcquisition gate{};
        for (uint64_t i = 0; i < t0; ++i) {
            const auto& meta = poses[2*i+1];
            auto status = gate.Observe(1, uint64_t(meta.rotation[0])*1000,
                                       uint64_t(meta.rotation[1])*1000,
                                       poses[2*i], meta.position, poses[2*t0+i].position);
            *anchor += 1ULL << (16 * unsigned(status));
        }
        return 0;
    }
    if (flags & (1ULL << 34)) {
        using Gate = vrx::ControllerAcquisition;
        Gate gate;
        constexpr uint64_t ms = 1000000;
        auto check = [&](unsigned t, unsigned capture, unsigned index, unsigned session = 1) {
            return gate.Observe(session, t * ms, capture * ms, poses[index], {0, .012f, .016f}, {});
        };
        if (check(100, 50, 0) != Gate::Confirm || check(108, 50, 0) != Gate::Confirm) return 1;
        if (check(150, 100, 0) != Gate::Confirm || check(167, 133, 1) != Gate::Discontinuity) return 2;
        if (check(200, 166, 1) != Gate::Confirm || check(233, 199, 1) != Gate::Confirm ||
            check(267, 233, 1) != Gate::Accept) return 3;
        if (check(268, 199, 0) != Gate::Stale || check(269, 233, 1) != Gate::Accept) return 4;
        if (gate.Observe(1, 270*ms, 233*ms-104, poses[1], {}, {}) != Gate::Accept ||
                gate.Observe(1, 271*ms, 233*ms+52, poses[1], {}, {}) != Gate::Accept ||
                gate.capture != 233*ms ||
                gate.Observe(1, 272*ms, 233*ms-50001, poses[1], {}, {}) != Gate::Stale) return 7;
        if (check(280, 250, 1, 2) != Gate::Confirm || check(313, 283, 1, 2) != Gate::Confirm ||
            check(346, 316, 1, 2) != Gate::Confirm || check(379, 349, 1, 2) != Gate::Accept) return 5;
        if (check(650, 620, 1, 2) != Gate::Confirm) return 6;
        HeadPose3D flip = poses[1];
        for (float& value : flip.rotation) value = -value;
        auto rotated = [&](unsigned t) {
            return gate.Observe(2, t*ms, (t-30)*ms, flip, {}, {});
        };
        if (rotated(683) != Gate::Confirm || rotated(716) != Gate::Confirm ||
                rotated(749) != Gate::Accept) return 8;
        flip.rotation = {0, 0, .70710678f, .70710678f};
        if (rotated(759) != Gate::Discontinuity) return 9;
        if (rotated(792) != Gate::Confirm || rotated(825) != Gate::Confirm ||
                rotated(858) != Gate::Accept) return 10;
        if (gate.Observe(2, 928*ms, 898*ms, poses[1], {}, {0, 0, -22}) != Gate::Accept) return 11;
        return 0;
    }
    if (flags & (1ULL << 45)) {
        // Raw S1154 levels 10..0. Compare the cold radio path, event
        // path and explicit release on both hands, with/without capacitance.
        static_assert(offsetof(vrx::ControllerButtons, squeeze) == 28 &&
                      offsetof(vrx::ControllerButtons, trigger) == 32);
        unsigned hand = flags & 1;
        if (t0 > 10 || t1 > 1) return 1;
        vrx::NordicImuSample raw{};
        raw.touches = t1 ? 4 : 0;
        raw.trigger = float(t0);
        raw.squeeze = 5;
        raw.stick_x = raw.stick_y = 8;
        vrx::ControllerButtonPacket radio{};
        if (vrx::EncodeButtons(raw, hand, {}, radio)) return 2;
        vrx::GatewayButtonState state{};
        vrx::ControllerGatewayEvent e{hand, 1, 100, 33, 4, 0.5f, 0};
        if (vrx::ApplyControllerGatewayEvent(e, state)) return 3;
        e.identifier = 4;
        e.component = 2;
        e.value = float(t1);
        if (vrx::ApplyControllerGatewayEvent(e, state)) return 4;
        e.component = 4;
        e.value = (10.f - float(t0)) / 10.f;
        if (vrx::ApplyControllerGatewayEvent(e, state)) return 5;
        const auto sent = state.controls;
        if (sent != radio.controls || sent.clicks ||
                sent.trigger != (t0 >= 9 ? 0.f : e.value) || sent.squeeze != 0.5f) return 6;
        *anchor = sent.touches | (uint64_t(sent.proximity) << 8) |
                  (uint64_t(sent.touches_alt) << 16) | (uint64_t(sent.proximity_alt) << 24) |
                  (uint64_t(__builtin_bit_cast(uint32_t, sent.trigger)) << 32);
        e.factory_timestamp++;
        e.value = 0;
        if (vrx::ApplyControllerGatewayEvent(e, state)) return 7;
        const auto& released = state.controls;
        if (released.touches != (t1 ? 16u : 0u) || released.proximity ||
                released.trigger || released.clicks || released.squeeze != 0.5f) return 8;
        e.component = 2;
        if (vrx::ApplyControllerGatewayEvent(e, state)) return 9;
        if (released.touches || released.proximity || released.touches_alt ||
                released.proximity_alt || released.trigger || released.clicks) return 10;
        return 0;
    }
    if (flags & (1ULL << 35)) {
        unsigned hand = flags & 1;
        vrx::GatewayButtonState state[2]{};
        state[hand].address = 77;
        vrx::ControllerGatewayEvent event{hand, 1, 300, 4, 2, 1.f, 0};
        if (vrx::ApplyControllerGatewayEvent(event, state[hand]) || state[hand].controls.clicks
                || state[hand].controls.trigger != 0 || state[hand ^ 1].Active(78)
                || !state[hand].Active(77)) return 1;
        event.component = 4;
        if (vrx::ApplyControllerGatewayEvent(event, state[hand]) || state[hand].controls.trigger != 1) return 2;
        for (float value : {0.1f, 0.2f, 1.f, 0.5f, 0.1f, 0.f}) {
            event.factory_timestamp++;
            event.value = value;
            const float expected = value <= 0.1f ? 0.f : value;
            if (vrx::ApplyControllerGatewayEvent(event, state[hand]) ||
                    state[hand].controls.trigger != expected) return 6;
            vrx::NordicImuSample raw{};
            raw.trigger = 10.f - value * 10.f;
            raw.squeeze = 9.f;
            vrx::ControllerButtonPacket sample{};
            if (vrx::EncodeButtons(raw, hand, {}, sample) ||
                    sample.controls.trigger != expected || sample.controls.squeeze != 0.1f)
                return 7;
        }
        event.value = 1;
        if (vrx::ApplyControllerGatewayEvent(event, state[hand])) return 8;
        auto radio = state[hand];
        const uint64_t start = event.factory_timestamp + 1;
        constexpr uint64_t step = 5000000;
        for (unsigned i = 0; i < 20; ++i)
            if (radio.ReconcileTrigger(start + step*i, 1.f)) return 9;
        if (radio.ReconcileTrigger(start + step*20, 0) ||
            radio.ReconcileTrigger(start + step*23, 0)) return 10; // radio gap
        for (unsigned i = 24; i <= 26; ++i)
            if (radio.ReconcileTrigger(start + step*i, 0)) return 11;
        if (!radio.ReconcileTrigger(start + step*27, 0) || radio.controls.trigger ||
            radio.ReconcileTrigger(start + step*28, 0)) return 12;
        if (vrx::ApplyControllerGatewayEvent(event, radio) != -ESTALE) return 13;
        event.factory_timestamp = start + step*29;
        if (vrx::ApplyControllerGatewayEvent(event, radio) || radio.controls.trigger != 1 ||
            radio.ReconcileTrigger(start, 0)) return 14;
        vrx::PendingButtons pending{};
        vrx::ControllerButtonPacket packet{};
        packet.address = 77;
        packet.controls = state[hand].controls;
        pending.Save(packet);
        if (pending.Ready(78)) return 3;
        packet.controls = {};
        pending.Save(packet);
        if (!pending.Ready(0) || pending.packet.controls.trigger != 0) return 4;
        vrx::MetaPairedControllers fresh{};
        unsigned delays = 0;
        int code = vrx::AwaitPairedControllers(fresh, [&](auto& current) {
            current.bound = {true, true};
            current.size = 1;
            current.controllers[0].address = 77;
            current.controllers[0].connected = 1;
            current.controllers[0].capabilities = hand ? 0x250 : 0x260;
            return 0;
        }, [&](int) { ++delays; return false; });
        return code || delays || fresh.size != 1 ? 5 : 0;
    }
    if (flags & (1ULL << 33)) {
        std::array<float, 4> rotation{};
        int rc = vrx::RegisterControllerSample(poses[0], poses[1], poses[2], target, t1,
                                               poses[3], rotation);
        if (rc) return rc;
        poses[3].position = vrx::ControllerAngularVelocityInQuest(poses[3], poses[4].position);
        return 0;
    }
    if (flags & (1ULL << 32)) {
        return vrx::CanPublishControllerPose(target, t1, t0, flags & 0xffff, flags & 0x10000)
                ? 0 : -1;
    }
#endif
    if (flags) {
        vrx::qvr::SampleResponse response{};
        response.rotation = poses[0].rotation;
        response.position = poses[0].position;
        response.target_ns = target;
        response.captured_ns = t0;
        response.sequence = 1;
        response.quality = 1;
        response.tracking_state = flags;
        return vrx::qvr::ValidSample(response, t1, target) ? 0 : -1;
    }
#ifdef SYSTEM_EXT
    std::array<float, 4> rotation{};
    return vrx::RegisterControllerSample(poses[0], poses[1], poses[2], target, t1,
                                         poses[3], rotation);
#else
    return vrx::ResolveFactoryHead(poses[0], t0, poses[1], t1, target,
                                   kFactoryHeadCalibration, *anchor, poses[3]);
#endif
}

// Provide freestanding memory operations for both partition probes.
extern "C" void* memset(void* dst, int value, size_t n) {
    for (size_t i = 0; i < n; ++i) static_cast<volatile unsigned char*>(dst)[i] = value;
    return dst;
}
extern "C" void* memcpy(void* dst, const void* src, size_t n) {
    for (size_t i = 0; i < n; ++i) static_cast<volatile unsigned char*>(dst)[i] =
        static_cast<const unsigned char*>(src)[i];
    return dst;
}
// Android libm expects the Bionic stack protector. Fail the emulation on error.
extern "C" void __stack_chk_fail() { __builtin_trap(); }
