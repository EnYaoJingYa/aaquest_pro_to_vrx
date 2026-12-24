#pragma once
#include "vrx_button_queue.h"
#include "vrx_hand_imu_queue.h"
#include "vrx_state_queue.h"
#include "vrx_streaming_client.h"
#include <list>

namespace vrx {
// One v74 ISensorClient can request all three streams. An unsuccessful
// replacement must leave both the previous reader and its siblings intact.
struct ControllerStreams {
    std::unique_ptr<ButtonWriter> input;
    std::unique_ptr<HandImuWriter> imu;
    std::unique_ptr<StateWriter> state;

    bool flush() {
        bool ready = true;
        if (state && !state->flush()) ready = false;
        if (input && !input->flush()) ready = false;
        if (imu && !imu->notify()) ready = false;
        return ready;
    }

    template<class Writer, class D>
    bool prepare(std::unique_ptr<Writer> ControllerStreams::* slot, const D& descriptor,
                 const FmqConfig& config) {
        auto next = Writer::attach(descriptor, config);
        if (!next) return false;
        this->*slot = std::move(next);
        return true;
    }
};

// The Binder adapter passes the original client token, never an address,
// a hand index, or a PID as a substitute for a subscription.
class ControllerClients final {
    using Base = android::hidl::base::V1_0::IBase;
    using Token = android::sp<Base>;
    using Streaming = android::sp<vendor::oculus::hardware::sensors::V1_0::IControllerStreamingClient>;
    struct Request { uint64_t address = 0, epoch = 0; };
    struct Death;
    struct OptionalSubscriber {
        uint64_t cookie;
        int32_t pid;
        uint32_t uid;
        uint32_t code;
        Token token;
        android::sp<android::hardware::hidl_death_recipient> death;
        std::shared_ptr<void> queue;
        std::unique_ptr<QueueSignal> signal;
        bool linked = false;
    };
    struct Subscriber {
        uint64_t cookie;
        int32_t pid;
        uint32_t uid;
        Token token;
        android::sp<android::hardware::hidl_death_recipient> death;
        ControllerStreams streams;
        bool linked = false;
        Streaming streaming{};
        Request hands[2]{};
    };
    struct Registry {
        std::mutex lock;
        std::list<Subscriber> clients;
        std::list<OptionalSubscriber> optional;
        void remove(uint64_t cookie);
    };
    std::shared_ptr<Registry> registry = std::make_shared<Registry>();
    std::mutex control;
    uint64_t next_cookie = 0;

public:
    enum class Status { ok, bad_client, bad_descriptor, link_error, full };
    Status prepareStateStream(const StateDescriptor&, const Token&, const FmqConfig&);
    Status prepareImuStream(const HandImuDescriptor&, const Token&, const FmqConfig&);
    Status prepareInputStream(const ButtonDescriptor&, const Token&, const FmqConfig&);
    Status attachOptional(const Token&, uint32_t code, std::shared_ptr<void> queue,
                          std::unique_ptr<QueueSignal> signal);
    // The three prepare calls and getStreamingClient may arrive in either order.
    Streaming streamingClient(const Token&, const std::function<Streaming(uint64_t)>& create);
    bool owns(uint64_t cookie);
    bool enable(uint64_t cookie, const ControllerBinding&);
    bool disable(uint64_t cookie, uint64_t address);
    // A haptic request must come from the owning process and target a hand
    // that this client both enabled and whose binding is still current.
    bool enabled(uint64_t cookie, const ControllerBinding& binding);
    // Bit per reference channel that this exact client has enabled.
    unsigned enabledChannels(uint64_t cookie);
    bool dispose(uint64_t cookie);
    ~ControllerClients();
    bool flush();

    // Only for serialized, nonblocking FMQ publication. No Binder calls,
    // descriptor changes or asynchronous references inside the visitor.
    template<class F>
    void visit(F&& publish) {
        std::lock_guard hold(registry->lock);
        for (auto& c : registry->clients)
            if (c.linked) publish(c.cookie, c.streams);
    }

    // Input and inertial delivery are per-address. State is independent:
    // a client must observe a connection before it can decide to enable it.
    template<class F>
    void visitEnabled(const ControllerBinding& binding, F&& publish) {
        if (binding.channel > 1 || !binding.address || !binding.epoch) return;
        std::lock_guard hold(registry->lock);
        for (auto& c : registry->clients) {
            const auto& hand = c.hands[binding.channel];
            if (c.linked && c.streaming && hand.address == binding.address && hand.epoch == binding.epoch)
                publish(c.cookie, c.streams);
        }
    }

private:
    Subscriber* callerLocked(uint64_t cookie);
    Status attach(const Token&, const std::function<void(Subscriber&)>&);
    template<class Writer, class D>
    Status prepare(std::unique_ptr<Writer> ControllerStreams::*, const D&, const Token&, const FmqConfig&);
};
}  // namespace vrx
