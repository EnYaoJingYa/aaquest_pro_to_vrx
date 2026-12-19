#include "vrx_controller_state_stream.h"
#include "vrx_controller_selection.h"

#include "vrx_controller_identity_cache.h"
#include "vrx_controller_paired.h"
#include "vrx_controller_nordic_query.h"
#include "vrx_controller_state_changes.h"
#include "vrx_meta_fmq_signal.h"

#include "vrx_controller_buttons.h"
#include "vrx_controller_gateway_buttons.h"
#include "vrx_controller_gateway_transport.h"
#include "vrx_controller_heads.h"
#include "vrx_quest_tracking_injection.h"
#include <hwbinder/IPCThreadState.h>
#include <fmq/MessageQueue.h>
#include <hidl/HidlBinderSupport.h>
#include <log/log.h>
#include <sys/system_properties.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstdlib>
#include <deque>
#include <memory>
#include <mutex>
#include <thread>
#include <vector>

namespace vrx {
namespace {
using android::sp;
using android::hardware::IBinder;
using android::hardware::Parcel;
using android::hardware::Status;
using Queue = android::hardware::MessageQueue<MetaPairedController,
        android::hardware::kSynchronizedReadWrite>;

constexpr char kProvider[] = "vendor.oculus.hardware.sensors@1.0::IControllerProvider";

class SubscriberDeath final : public IBinder::DeathRecipient {
public:
    void binderDied(const android::wp<IBinder>&) override { dead.store(true); }
    std::atomic<bool> dead{false};
};

// Provider diagnostic only. All calls run under StatePublisher::mutex_.
// The quotas survive client churn. No raw Binder, address or payload logs.
// epoch is the existing radio binding generation (not the reader epoch).
// queue_revision identifies a subscription within this publisher instance.
struct ProviderTrace {
    struct Hand {
        unsigned samples = 0;
        uint64_t previous_epoch = 0;
    };
    Hand hands[2]{};
    uint64_t queue_revision = 0;
    static inline unsigned prepare_budget = 64;
    static inline unsigned command_budget = 64;
    static inline unsigned delivery_budget = 256;
    void Prepare(const char* label, int pid, uint64_t epoch, uint64_t revision, size_t capacity) {
        queue_revision = revision;
        if (pid <= 0 || !prepare_budget) return;
        --prepare_budget;
        ALOGI("VRXTrace %s prepare pid=%d epoch=%llu capacity=%zu epoch_scope=provider_binding queue_revision=%llu",
              label, pid, (unsigned long long)epoch, capacity, (unsigned long long)revision);
    }
    static void Command(unsigned& count, int pid, const std::array<uint64_t, 2>& bindings,
                        bool refreshing, uint64_t requested, uint64_t epoch, uint64_t revision) {
        if (pid <= 0 || !command_budget || count >= 12) return;
        int hand = -1;
        if (!refreshing && requested && bindings[0] != bindings[1]) {
            if (bindings[0] == requested) hand = 0;
            else if (bindings[1] == requested) hand = 1;
        }
        ++count;
        --command_budget;
        ALOGI("VRXTrace command=3 result=0 pid=%d epoch=%llu hand=%d seq=%llu "
              "epoch_scope=provider_binding seq_scope=provider_revision",
              pid, (unsigned long long)epoch, hand, (unsigned long long)revision);
    }
    void Delivered(const char* label, int pid, uint64_t epoch, unsigned hand, uint64_t n) {
        if (pid <= 0 || !queue_revision || !delivery_budget || hand > 1 || !n) return;
        auto& state = hands[hand];
        if (state.samples >= 16) return;
        if (state.samples >= 3 && state.previous_epoch == epoch &&
                n != 8 && n != 32 && n != 128 && n % 5000 != 0) return;
        ++state.samples;
        state.previous_epoch = epoch;
        --delivery_budget;
        ALOGI("VRXTrace %s delivered pid=%d epoch=%llu hand=%u seq=%llu "
              "epoch_scope=provider_binding seq_scope=fmq_written wake=0 queue_revision=%llu",
              label, pid, (unsigned long long)epoch, hand, (unsigned long long)n,
              (unsigned long long)queue_revision);
    }
};

struct StreamControl {
    unsigned trace_commands = 0;
    sp<IBinder> client;
    sp<SubscriberDeath> death = new SubscriberDeath();
    ControllerSelection selection;
    int pid = -1;
    ~StreamControl() {
        if (client) client->unlinkToDeath(death);
    }
};

struct Subscription {
    sp<IBinder> client;
    sp<SubscriberDeath> death = new SubscriberDeath();
    std::unique_ptr<Queue> queue;
    MetaFmqSignal signal;
    MetaPairedControllers observed;
    std::deque<MetaPairedController> pending;
    bool pending_wake = false;

    ~Subscription() {
        if (client) client->unlinkToDeath(death);
    }
};

// Update each hand only on complete observations. A departed, previously connected address
// must receive its disconnect before the replacement in that hand can be published.
bool Publish(Subscription& stream, const MetaPairedControllers& current) {
    MetaPairedControllers resolved;
    if (!ResolveControllerObservations(stream.observed, current, resolved)) return true;
    const auto change = CompareControllerStates(stream.observed, resolved);
    // One-record queues work. Keep observed edges in order through short reader stalls.
    // A persistently stalled client cannot accumulate unbounded memory in the service.
    if (stream.pending.size() + change.count > 64) return false;
    stream.pending.insert(stream.pending.end(), change.records.begin(), change.records.begin() + change.count);
    stream.observed = resolved;
    while (!stream.pending.empty() && stream.queue->write(&stream.pending.front(), 1)) {
        const auto& event = stream.pending.front();
        ALOGI("Nordic state delivered slot=%u connected=%u pending=%zu",
              (event.capabilities & 0x10) ? 1u : 0u, unsigned(event.connected),
              stream.pending.size() - 1);
        if (event.connected)
            ALOGI("Nordic battery delivered slot=%u percent=%.0f",
                  (event.capabilities & 0x10) ? 1u : 0u, double(event.battery_percent));
        stream.pending.pop_front();
        stream.pending_wake = true;
    }
    if (stream.pending_wake) stream.pending_wake = stream.signal.Wake() != 0;
    return true;
}

using MotionQueue = android::hardware::MessageQueue<ControllerImuPacket,
        android::hardware::kSynchronizedReadWrite>;

using ButtonQueue = android::hardware::MessageQueue<ControllerButtonPacket,
        android::hardware::kSynchronizedReadWrite>;

template<class Packet>
struct SensorStream {
    using Fmq = android::hardware::MessageQueue<Packet, android::hardware::kSynchronizedReadWrite>;
    static constexpr bool is_input = std::is_same_v<Packet, ControllerButtonPacket>;
    static constexpr auto label = is_input ? "ControllerInput" : "ControllerIMU";
    ControllerButtons previous[2]{};
    uint64_t address[2]{};
    uint64_t binding[2]{};
    sp<IBinder> client;
    sp<SubscriberDeath> death = new SubscriberDeath();
    std::unique_ptr<Fmq> queue;
    MetaFmqSignal signal;
    int pid = -1, wake = 0;
    uint64_t start = 0, written[2]{}, dropped = 0;

    ProviderTrace trace;
    void Report(const char* phase) {
        const size_t depth = queue->availableToRead();
        ALOGI("%s %s pid=%d left=%llu right=%llu depth=%zu dropped=%llu wake=%d",
              label, phase, pid, (unsigned long long)written[0], (unsigned long long)written[1],
              depth, (unsigned long long)dropped, wake);
    }
    void Push(unsigned hand, const Packet& packet, uint64_t generation) {
        if (packet.tracking_ns < start || death->dead.load()) return;
        if constexpr (is_input) {
            if (address[hand] == packet.address && binding[hand] == generation &&
                    previous[hand] == packet.controls) return;
        }
        if (!queue->write(&packet, 1)) {
            if constexpr (!is_input) {
                if (wake) wake = signal.Wake();
            }
            if (++dropped == 1 || dropped % 5000 == 0) Report("full");
            return;
        }
        wake = signal.Wake();
        if constexpr (is_input) {
            // Last edge (e.g. release) may never be followed by another
            // sample. Retry the notification, not the committed packet.
            if (wake) {
                const int first = wake;
                const bool transient = first == -EINTR || first == -EAGAIN || first == -ENOMEM;
                if (transient) wake = signal.RetryPendingWriteWake(death->dead);
                ALOGW("ControllerInput wake pid=%d hand=%u first=%d retry_eligible=%d status=%d",
                      pid, hand, first, int(transient), wake);
            }
            address[hand] = packet.address;
            previous[hand] = packet.controls;
            binding[hand] = generation;
        }
        auto n = ++written[hand];
        if (!wake) trace.Delivered(label, pid, generation, hand, n);
        if (n == 1 || n == 128 || n % 5000 == 0) Report("write");
    }
    ~SensorStream() {
        if (client) {
            Report("retire");
            client->unlinkToDeath(death);
        }
    }
};

using MotionStream = SensorStream<ControllerImuPacket>;
using InputStream = SensorStream<ControllerButtonPacket>;

uint64_t NowNs() {
    using namespace std::chrono;
    return duration_cast<nanoseconds>(steady_clock::now().time_since_epoch()).count();
}

// v74 registers provider-wide queues before individual controllers connect.
// See ControllerProviderEndpoint::prepareCurlStream (0xec52c..0xeccc8).
// A subscription owns a real EventFlag, FMQ and death notification. This
// operation does not assert that a device exists or has any of these sensors.
// Only physical sources with validated formats can ever publish a record.
struct OptionalSubscription {
    uint32_t code;
    int pid;
    sp<IBinder> client;
    sp<SubscriberDeath> death = new SubscriberDeath();
    MetaFmqSignal signal;
    std::shared_ptr<void> mapping;
    ~OptionalSubscription() {
        if (client) {
            ALOGI("controller optional queue retired code=%u pid=%d", code, pid);
            client->unlinkToDeath(death);
        }
    }
};

template<size_t N>
using OptionalQueue = android::hardware::MessageQueue<std::array<uint64_t, N / 8>,
        android::hardware::kSynchronizedReadWrite>;
using PoseQueue = OptionalQueue<152>;

struct PoseSubscription {
    int pid = -1;
    sp<IBinder> client;
    sp<SubscriberDeath> death = new SubscriberDeath();
    MetaFmqSignal signal;
    std::unique_ptr<PoseQueue> queue;
    uint64_t written = 0;
    uint64_t dropped = 0;

    ~PoseSubscription() {
        if (client) client->unlinkToDeath(death);
    }

    void Push(const ControllerPoseInput& packet) {
        if (!queue || death->dead.load()) return;
        std::array<uint64_t, 19> wire{};
        static_assert(sizeof(wire) == sizeof(packet.bytes));
        std::memcpy(wire.data(), packet.bytes.data(), sizeof(wire));
        if (!queue->write(&wire, 1)) {
            if (++dropped == 1 || dropped % 100 == 0)
                ALOGW("ControllerPose full pid=%d written=%llu dropped=%llu",
                      pid, (unsigned long long)written, (unsigned long long)dropped);
            return;
        }
        const int wake = signal.Wake();
        if (!wake) {
            ++written;
            if (written == 1 || written % 500 == 0)
                ALOGI("ControllerPose write pid=%d count=%llu", pid,
                      (unsigned long long)written);
        } else {
            if (++dropped == 1 || dropped % 100 == 0)
                ALOGW("ControllerPose wake pid=%d error=%d", pid, wake);
        }
    }
};

class StatePublisher {
public:
    StatePublisher() : worker_([this] { Run(); }), motion_([this] { MotionLoop(); }) {
        head_reader_ = std::make_unique<ControllerHeadReader>();
        const int heads = head_reader_->Start();
        if (heads) ALOGW("controller head reader unavailable result=%d", heads);
        else ALOGI("controller head reader ready");
        ControllerGatewayCallbacks callbacks;
        callbacks.pose = [this](const ControllerGatewayPose& sample) { GatewayPose(sample); };
        callbacks.invalid = [this](unsigned hand) { GatewayPoseInvalid(hand); };
        callbacks.event = [this](const ControllerGatewayEvent& event) { GatewayEvent(event); };
        callbacks.connection = [this](bool connected) {
            if (!connected) {
                gateway_authoritative_ = false;
                ClearGatewayButtons();
            }
        };
        gateway_ = std::make_unique<ControllerGatewayTransport>(std::move(callbacks));
        const int result = gateway_->Start();
        if (result) ALOGW("controller gateway socket unavailable result=%d", result);
        quest_injection_ = std::make_unique<QuestTrackingInjection>();
        pose_worker_ = std::thread([this] { PoseLoop(); });
    }
    ~StatePublisher() {
        {
            std::lock_guard lock(pose_mutex_);
            pose_stopped_ = true;
        }
        pose_changed_.notify_all();
        if (pose_worker_.joinable()) pose_worker_.join();
        if (quest_injection_) quest_injection_->Stop();
        if (gateway_) gateway_->Stop();
        if (head_reader_) head_reader_->Stop();
        {
            std::lock_guard lock(mutex_);
            stopped_ = true;
        }
        condition_.notify_all();
        worker_.join();
        motion_.join();
    }

    int GatewayHaptic(uint64_t address, int64_t duration_ns, float frequency_hz,
                      float amplitude) {
        unsigned hand = 2;
        {
            std::lock_guard lock(mutex_);
            if (address && addresses_[0] == address) hand = 0;
            else if (address && addresses_[1] == address) hand = 1;
        }
        if (hand > 1) return -ENOENT;
        return gateway_ ? gateway_->Haptic(hand, duration_ns, frequency_hz, amplitude)
                        : -ENOTCONN;
    }

    uint64_t GatewayAddress(unsigned hand) {
        if (hand > 1) return 0;
        std::lock_guard lock(mutex_);
        return addresses_[hand];
    }

    bool Attach(const std::shared_ptr<StreamControl>& control) {
        std::lock_guard lock(mutex_);
        controls_.erase(std::remove_if(controls_.begin(), controls_.end(),
            [](const auto& c) { return c.expired(); }), controls_.end());
        if (controls_.size() >= 32) return false;
        controls_.push_back(control);
        return true;
    }

    int ProfileHand(uint64_t address, bool cms, uint8_t policy) {
        std::lock_guard lock(mutex_);
        return vrx::ProfileHand(addresses_, force_refresh_, address, cms, policy);
    }

    int AddressHand(uint64_t address) {
        std::lock_guard lock(mutex_);
        return vrx::AddressHand(addresses_, force_refresh_, address);
    }

    bool Change(StreamControl& control, uint32_t code, uint64_t address) {
        std::lock_guard lock(mutex_);
        if (code == 2) return control.selection.CanQuery(address);
        if (code == 1) control.selection.Dispose();
        else if (!control.selection.Set(address, code == 3)) return false;
        ++revision_;
        if (code == 3)
            ProviderTrace::Command(control.trace_commands, control.pid, addresses_, force_refresh_,
                                   address, generation_, revision_);
        condition_.notify_all();
        return true;
    }

    meta::Result Add(const Queue::Descriptor& descriptor, const sp<IBinder>& client,
                     const meta::FmqConfig& config) {
        if (!client || !client->remoteBinder()) return meta::Result::invalid_client;
        if (descriptor.getQuantum() != sizeof(MetaPairedController) ||
                descriptor.getFlags() != android::hardware::kSynchronizedReadWrite ||
                descriptor.grantors().size() < 3 || descriptor.grantors().size() > 4) {
            return meta::Result::invalid_request;
        }
        auto stream = std::make_shared<Subscription>();
        stream->queue = std::make_unique<Queue>(descriptor, false);
        if (!stream->queue->isValid() || !stream->queue->getQuantumCount() ||
                stream->signal.Initialize(config) != 0) return meta::Result::invalid_request;
        if (client->linkToDeath(stream->death) != android::OK) return meta::Result::invalid_client;
        stream->client = client;
        {
            std::lock_guard lock(mutex_);
            // Preparing a new queue for this same returning client retires its old mapping.
            streams_.erase(std::remove_if(streams_.begin(), streams_.end(), [&](const auto& old) {
                return old->death->dead.load() || old->client == client;
            }), streams_.end());
            streams_.push_back(std::move(stream));
            ++revision_;
        }
        condition_.notify_all();
        return meta::Result::success;
    }

    meta::Result Add(const MotionQueue::Descriptor& descriptor, const sp<IBinder>& client,
                     const meta::FmqConfig& config) {
        return Subscribe<ControllerImuPacket>(descriptor, client, config, motions_);
    }

    meta::Result Add(const ButtonQueue::Descriptor& descriptor, const sp<IBinder>& client,
                     const meta::FmqConfig& config) {
        return Subscribe<ControllerButtonPacket>(descriptor, client, config, inputs_);
    }

    meta::Result SubscribePose(const PoseQueue::Descriptor& descriptor,
                               const sp<IBinder>& client, const meta::FmqConfig& config) {
        if (!client || !client->remoteBinder()) return meta::Result::invalid_client;
        if (descriptor.getQuantum() != sizeof(ControllerPoseInput)
                || descriptor.getFlags() != android::hardware::kSynchronizedReadWrite
                || descriptor.grantors().size() < 3 || descriptor.grantors().size() > 4)
            return meta::Result::invalid_request;
        auto stream = std::make_shared<PoseSubscription>();
        stream->queue = std::make_unique<PoseQueue>(descriptor, false);
        if (!stream->queue->isValid() || !stream->queue->getQuantumCount()
                || stream->queue->availableToRead()
                || stream->signal.Initialize(config))
            return meta::Result::invalid_request;
        if (client->linkToDeath(stream->death) != android::OK)
            return meta::Result::invalid_client;
        stream->client = client;
        stream->pid = android::hardware::IPCThreadState::self()->getCallingPid();
        {
            std::lock_guard lock(mutex_);
            PruneOptional(21, client);
            pose_streams_.erase(std::remove_if(pose_streams_.begin(), pose_streams_.end(),
                [&](const auto& old) {
                    return old->death->dead.load() || old->client == client;
                }), pose_streams_.end());
            if (pose_streams_.size() >= 8) return meta::Result::error;
            pose_streams_.push_back(std::move(stream));
            ++revision_;
            ALOGI("ControllerPose prepare pid=%d capacity=%zu",
                  pose_streams_.back()->pid,
                  pose_streams_.back()->queue->getQuantumCount());
        }
        condition_.notify_all();
        return meta::Result::success;
    }

    template<class Packet>
    meta::Result Subscribe(const typename SensorStream<Packet>::Fmq::Descriptor& descriptor,
            const sp<IBinder>& client, const meta::FmqConfig& config,
            std::vector<std::shared_ptr<SensorStream<Packet>>>& clients) {
        if (!client || !client->remoteBinder()) return meta::Result::invalid_client;
        if (descriptor.getQuantum() != sizeof(Packet) ||
                descriptor.getFlags() != android::hardware::kSynchronizedReadWrite ||
                descriptor.grantors().size() < 3 || descriptor.grantors().size() > 4)
            return meta::Result::invalid_request;
        auto s = std::make_shared<SensorStream<Packet>>();
        s->queue = std::make_unique<typename SensorStream<Packet>::Fmq>(descriptor, false);
        if (!s->queue->isValid() || !s->queue->getQuantumCount() ||
                s->queue->availableToRead() || s->signal.Initialize(config))
            return meta::Result::invalid_request;
        if (client->linkToDeath(s->death) != android::OK) return meta::Result::invalid_client;
        s->client = client;
        s->pid = android::hardware::IPCThreadState::self()->getCallingPid();
        {
            std::lock_guard lock(mutex_);
            clients.erase(std::remove_if(clients.begin(), clients.end(), [&](const auto& old) {
                return old->death->dead.load() || old->client == client;
            }), clients.end());
            if (clients.size() >= 16) return meta::Result::error;
            s->start = NowNs();
            clients.push_back(s);
            ++revision_;
            const auto capacity = s->queue->getQuantumCount();
            ALOGI("%s prepare pid=%d capacity=%zu", s->label, s->pid, capacity);
            s->trace.Prepare(s->label, s->pid, generation_, revision_, capacity);
        }
        condition_.notify_all();
        return meta::Result::success;
    }

    template<size_t N>
    meta::Result RegisterOptional(uint32_t code, const typename OptionalQueue<N>::Descriptor& descriptor,
            const sp<IBinder>& client, const meta::FmqConfig& config) {
        static_assert(N && !(N % 8));
        if (!client || !client->remoteBinder()) return meta::Result::invalid_client;
        if (descriptor.getQuantum() != N ||
                descriptor.getFlags() != android::hardware::kSynchronizedReadWrite ||
                descriptor.grantors().size() < 3 || descriptor.grantors().size() > 4)
            return meta::Result::invalid_request;
        auto queue = std::make_shared<OptionalQueue<N>>(descriptor, false);
        if (!queue->isValid() || !queue->getQuantumCount() || queue->availableToRead())
            return meta::Result::invalid_request;
        auto s = std::make_shared<OptionalSubscription>();
        s->mapping = queue;
        s->pid = android::hardware::IPCThreadState::self()->getCallingPid();
        s->code = code;
        if (s->signal.Initialize(config)) return meta::Result::invalid_request;
        if (client->linkToDeath(s->death) != android::OK) return meta::Result::invalid_client;
        s->client = client;
        {
            std::lock_guard lock(mutex_);
            PruneOptional(code, client);
            if (optional_.size() >= 64) return meta::Result::error;
            optional_.push_back(s);
            ALOGI("controller optional queue registered code=%u pid=%d quantum=%zu capacity=%zu source=absent",
                  code, s->pid, N, queue->getQuantumCount());
        }
        condition_.notify_all();
        return meta::Result::success;
    }

private:
    void PruneOptional(uint32_t code, const sp<IBinder>& client) {
        optional_.erase(std::remove_if(optional_.begin(), optional_.end(), [&](const auto& s) {
            return s->death->dead.load() || (s->code == code && s->client == client);
        }), optional_.end());
    }
    using Addresses = std::array<uint64_t, 2>;

    // Called under mutex_. One client may own multiple active stream handles.
    bool Selected(const sp<IBinder>& client, int pid, uint64_t address) const {
        for (const auto& weak : controls_) {
            const auto c = weak.lock();
            if (c && c->pid == pid && c->client == client && !c->death->dead.load() &&
                    c->selection.Accepts(address)) return true;
        }
        return false;
    }

    // Only the state worker queries the radio. Fail closed on an incomplete
    // identity and discard the old ring cursor on every binding change.
    void Bind(const MetaPairedControllers& observations) {
        const auto next = ResolveInputBindings(identities_, observations);
        if (identities_ == next) return;
        identities_ = next;
        for (size_t i = 0; i < next.size(); ++i) addresses_[i] = next[i].address;
        ++generation_;
        condition_.notify_all();
    }

    void PublishGatewayButtonsLocked(unsigned hand, uint64_t address,
                                   const ControllerButtons& controls,
                                   uint64_t tracking_ns, uint64_t arrival_ns) {
        ControllerButtonPacket packet{};
        packet.address = address;
        packet.tracking_ns = tracking_ns;
        packet.processing_ns = tracking_ns;
        packet.arrival_ns = arrival_ns;
        packet.controls = controls;
        for (const auto& stream : inputs_) {
            if (Selected(stream->client, stream->pid, address))
                stream->Push(hand, packet, generation_);
        }
    }

    void GatewayEvent(const ControllerGatewayEvent& event) {
        if (event.hand > 1) return;
        const uint64_t arrival = NowNs();
        std::lock_guard lock(mutex_);
        const uint64_t address = addresses_[event.hand];
        if (!address) return;
        auto& state = gateway_buttons_[event.hand];
        if (state.address != address) {
            state = {};
            state.address = address;
        }
        const int result = ApplyControllerGatewayEvent(event, state);
        if (result) {
            if (++gateway_event_rejects_ == 1 || gateway_event_rejects_ % 100 == 0)
                ALOGW("gateway input reject=%d identifier=%d component=%d hand=%u",
                      result, event.identifier, event.component, event.hand);
            return;
        }
        gateway_authoritative_ = true;
        uint64_t tracking = arrival;
        if (event.factory_timestamp > 0
                && static_cast<uint64_t>(event.factory_timestamp) <= arrival
                && arrival - static_cast<uint64_t>(event.factory_timestamp) <= 1000000000ULL)
            tracking = static_cast<uint64_t>(event.factory_timestamp);
        PublishGatewayButtonsLocked(event.hand, address, state.controls, tracking, arrival);
    }

    void ClearGatewayButtons() {
        const uint64_t arrival = NowNs();
        std::lock_guard lock(mutex_);
        for (unsigned hand = 0; hand < 2; ++hand) {
            auto& state = gateway_buttons_[hand];
            const uint64_t address = state.address ? state.address : addresses_[hand];
            if (address && state.controls != ControllerButtons{})
                PublishGatewayButtonsLocked(hand, address, {}, arrival, arrival);
            state = {};
        }
    }

    void GatewayPose(const ControllerGatewayPose& sample) {
        const uint64_t now = NowNs();
        {
            std::lock_guard lock(mutex_);
            gateway_authoritative_ = true;
            gateway_poses_[sample.hand] = sample;
            ++gateway_pose_updates_[sample.hand];
            const uint64_t target =
                sample.target_ns > 0 ? static_cast<uint64_t>(sample.target_ns) : 0;
            const uint64_t age = target && now >= target ? now - target : 0;
            if (gateway_pose_updates_[sample.hand] <= 10
                    || gateway_pose_updates_[sample.hand] % 500 == 0)
                ALOGI("gateway pose hand=%u updates=%llu quality=%.3f age_us=%llu "
                      "body=%.3f,%.3f,%.3f body_q=%.3f,%.3f,%.3f,%.3f "
                      "grip=%.3f,%.3f,%.3f grip_q=%.3f,%.3f,%.3f,%.3f",
                      sample.hand,
                      (unsigned long long)gateway_pose_updates_[sample.hand],
                      double(sample.quality),
                      (unsigned long long)(age / 1000),
                      double(sample.body.position[0]),
                      double(sample.body.position[1]),
                      double(sample.body.position[2]),
                      double(sample.body.orientation[0]),
                      double(sample.body.orientation[1]),
                      double(sample.body.orientation[2]),
                      double(sample.body.orientation[3]),
                      double(sample.grip.position[0]),
                      double(sample.grip.position[1]),
                      double(sample.grip.position[2]),
                      double(sample.grip.orientation[0]),
                      double(sample.grip.orientation[1]),
                      double(sample.grip.orientation[2]),
                      double(sample.grip.orientation[3]));
        }
        {
            std::lock_guard lock(pose_mutex_);
            pose_mailbox_[sample.hand] = sample;
            pose_mailbox_valid_[sample.hand] = true;
            pose_pending_[sample.hand] = true;
        }
        pose_changed_.notify_all();
    }

    void GatewayPoseInvalid(unsigned hand) {
        if (hand > 1) return;
        {
            std::lock_guard lock(mutex_);
            gateway_poses_[hand] = {};
            if (++gateway_pose_invalid_[hand] == 1
                    || gateway_pose_invalid_[hand] % 100 == 0)
                ALOGW("gateway pose invalid hand=%u count=%llu", hand,
                      (unsigned long long)gateway_pose_invalid_[hand]);
        }
        {
            std::lock_guard lock(pose_mutex_);
            pose_mailbox_valid_[hand] = false;
            pose_pending_[hand] = true;
        }
        pose_changed_.notify_all();
    }

    void PoseLoop() {
        std::array<bool, 2> lost{};
        std::array<uint64_t, 2> last_loss_ns{};
        std::array<uint64_t, 2> last_valid_ns{};
        std::array<uint64_t, 2> addresses{};
        constexpr uint64_t kLossGraceNs = 250'000'000ULL;
        const auto timeout_expired = [&](unsigned hand, uint64_t now) {
            const uint64_t address = addresses[hand];
            if (!address || lost[hand] || !last_valid_ns[hand]
                    || now < last_valid_ns[hand]
                    || now - last_valid_ns[hand] < kLossGraceNs) {
                return false;
            }
            if (quest_injection_) quest_injection_->Invalidate(hand);
            ALOGI("pose_timeout hand=%u address=%llu timestamp=%llu age_ms=%llu",
                  hand, (unsigned long long)address,
                  (unsigned long long)now,
                  (unsigned long long)((now - last_valid_ns[hand]) / 1000000));
            lost[hand] = true;
            last_loss_ns[hand] = now;
            return true;
        };
        while (true) {
            std::array<ControllerGatewayPose, 2> samples{};
            std::array<bool, 2> valid{};
            std::array<bool, 2> pending{};
            bool woke_with_pending = false;
            {
                std::unique_lock lock(pose_mutex_);
                const auto ready = [&] {
                    return pose_stopped_ || pose_pending_[0] || pose_pending_[1];
                };
                auto deadline = std::chrono::steady_clock::time_point::max();
                for (unsigned hand = 0; hand < 2; ++hand) {
                    if (!addresses[hand] || lost[hand] || !last_valid_ns[hand])
                        continue;
                    const uint64_t due = last_valid_ns[hand] + kLossGraceNs;
                    const auto point = std::chrono::steady_clock::time_point(
                            std::chrono::nanoseconds(due));
                    if (point < deadline) deadline = point;
                }
                if (deadline == std::chrono::steady_clock::time_point::max()) {
                    pose_changed_.wait(lock, ready);
                    woke_with_pending = pose_pending_[0] || pose_pending_[1];
                } else {
                    woke_with_pending = pose_changed_.wait_until(lock, deadline, ready);
                }
                if (pose_stopped_) break;
                for (unsigned hand = 0; hand < 2; ++hand) {
                    samples[hand] = pose_mailbox_[hand];
                    valid[hand] = pose_mailbox_valid_[hand];
                    pending[hand] = pose_pending_[hand];
                    pose_pending_[hand] = false;
                }
            }
            if (!woke_with_pending) {
                const uint64_t now = NowNs();
                bool any_expired = false;
                for (unsigned hand = 0; hand < 2; ++hand)
                    any_expired = timeout_expired(hand, now) || any_expired;
                if (!any_expired) continue;
            }
            // A pending update on one hand must not postpone the other
            // controller's independent loss deadline.
            const uint64_t timeout_now = NowNs();
            for (unsigned hand = 0; hand < 2; ++hand)
                if (!pending[hand]) (void)timeout_expired(hand, timeout_now);
            for (unsigned hand = 0; hand < 2; ++hand) {
                if (!pending[hand]) continue;
                const uint64_t address = GatewayAddress(hand);
                if (address != addresses[hand]) {
                    addresses[hand] = address;
                    lost[hand] = false;
                    last_valid_ns[hand] = 0;
                }
                if (!address || !valid[hand] || samples[hand].target_ns <= 0) {
                    const uint64_t now = NowNs();
                    const uint64_t age = last_valid_ns[hand] && now >= last_valid_ns[hand]
                        ? now - last_valid_ns[hand] : 0;
                    if (address && !lost[hand]
                            && (!last_valid_ns[hand] || age >= kLossGraceNs)) {
                        if (quest_injection_) quest_injection_->Invalidate(hand);
                        ALOGI("pose_loss hand=%u address=%llu timestamp=%llu age_ms=%llu",
                              hand, (unsigned long long)address,
                              (unsigned long long)now,
                              (unsigned long long)(age / 1000000));
                        lost[hand] = true;
                        last_loss_ns[hand] = now;
                    }
                    continue;
                }
                HeadPose3D quest_head, lenovo_head, body, aligned;
                // PoseInput carries the controller body/IMU pose. Quest's
                // device profile applies its grip/aim local correction once.
                // VRX's finalized grip pose already contains the VRX 42.34 deg
                // local correction; injecting it here rotates the displayed
                // controller mesh when the physical controller is straight.
                // Keep the real body pose on this transport boundary.
                body.rotation = samples[hand].body.orientation;
                body.position = samples[hand].body.position;
                std::array<float, 4> quest_from_lenovo{0, 0, 0, 1};
                int result = head_reader_->Sample(
                    static_cast<uint64_t>(samples[hand].target_ns), quest_head, lenovo_head);
                bool identity_fallback = false;
                if (!result) {
                    result = AlignControllerBodyToQuest(
                        quest_head, lenovo_head, body, aligned, quest_from_lenovo);
                }
                if (result) {
                    // Diagnostic only: expose the real VRX OpenXR pose without
                    // the unavailable Quest-head registration to verify consumer
                    // ownership. This is not a final coordinate transform.
                    identity_fallback = true;
                    const int head_result = result;
                    aligned = body;
                    result = 0;
                    if (++identity_align_fallbacks_[hand] == 1
                            || identity_align_fallbacks_[hand] % 1000 == 0)
                        ALOGW("controller pose align diagnostic=identity hand=%u head_result=%d count=%llu "
                              "quest_head=%.3f,%.3f,%.3f lenovo_head=%.3f,%.3f,%.3f "
                              "raw_body=%.3f,%.3f,%.3f",
                              hand, head_result,
                              (unsigned long long)identity_align_fallbacks_[hand],
                              double(quest_head.position[0]),
                              double(quest_head.position[1]),
                              double(quest_head.position[2]),
                              double(lenovo_head.position[0]),
                              double(lenovo_head.position[1]),
                              double(lenovo_head.position[2]),
                              double(body.position[0]),
                              double(body.position[1]),
                              double(body.position[2]));
                }
                if (!result && !identity_fallback) {
                    const uint64_t aligned_count = ++aligned_samples_logged_[hand];
                    if (aligned_count <= 3 || aligned_count % 600 == 0)
                        ALOGI("controller align hand=%u source=quest-qvr aligned=%llu "
                              "quest_head=%.3f,%.3f,%.3f lenovo_head=%.3f,%.3f,%.3f "
                              "raw_body=%.3f,%.3f,%.3f raw_grip=%.3f,%.3f,%.3f "
                              "final_body=%.3f,%.3f,%.3f",
                              hand, (unsigned long long)aligned_count,
                              double(quest_head.position[0]),
                              double(quest_head.position[1]),
                              double(quest_head.position[2]),
                              double(lenovo_head.position[0]),
                              double(lenovo_head.position[1]),
                              double(lenovo_head.position[2]),
                              double(body.position[0]),
                              double(body.position[1]),
                              double(body.position[2]),
                              double(samples[hand].grip.position[0]),
                              double(samples[hand].grip.position[1]),
                              double(samples[hand].grip.position[2]),
                              double(aligned.position[0]),
                              double(aligned.position[1]),
                              double(aligned.position[2]));
                }
                if (!result) {
                    const auto linear = Rotate3(
                        quest_from_lenovo, samples[hand].linear_velocity);
                    const auto angular = Rotate3(
                        quest_from_lenovo, samples[hand].angular_velocity);
                    const auto linear_acceleration = Rotate3(
                        quest_from_lenovo, samples[hand].linear_acceleration);
                    const ControllerPose pose{aligned.rotation, aligned.position};
                    result = quest_injection_
                            && quest_injection_->Submit(
                                hand, address, pose, linear, angular,
                                linear_acceleration)
                            ? 0 : -ENOTCONN;
                    if (!result) {
                        const uint64_t log_count = ++pose_input_logged_[hand];
                        if (log_count <= 3 || log_count % 600 == 0) {
                            ALOGI("quest host pose hand=%u address=%llu "
                                  "path=injection timestamp=%lld quality=%.3f "
                                  "body=%.3f,%.3f,%.3f",
                                  hand, (unsigned long long)address,
                                  (long long)samples[hand].target_ns,
                                  double(samples[hand].quality),
                                  double(pose.position[0]),
                                  double(pose.position[1]),
                                  double(pose.position[2]));
                        }
                    }
                }
                if (result) {
                    const uint64_t now = NowNs();
                    const uint64_t age = last_valid_ns[hand] && now >= last_valid_ns[hand]
                        ? now - last_valid_ns[hand] : 0;
                    if (!lost[hand]
                            && (!last_valid_ns[hand] || age >= kLossGraceNs)) {
                        if (quest_injection_) quest_injection_->Invalidate(hand);
                        ALOGI("pose_loss hand=%u address=%llu timestamp=%llu "
                              "age_ms=%llu reason=%d",
                              hand, (unsigned long long)address,
                              (unsigned long long)now,
                              (unsigned long long)(age / 1000000), result);
                        lost[hand] = true;
                        last_loss_ns[hand] = now;
                    }
                    if (++pose_failures_[hand] == 1 || pose_failures_[hand] % 1000 == 0)
                        ALOGW("controller pose align hand=%u result=%d failures=%llu",
                              hand, result, (unsigned long long)pose_failures_[hand]);
                } else {
                    lost[hand] = false;
                    last_valid_ns[hand] = NowNs();
                }
            }
        }
    }

    void MotionLoop() {
        using namespace std::chrono;
        std::unique_ptr<NordicSource> source;
        auto retry = steady_clock::time_point::min();
        uint64_t epoch = 0;
        int open_error = -EINPROGRESS;
        std::array<uint64_t, 2> counts{}, stamps{}, rejects{};
        std::unique_lock lock(mutex_);
        while (!stopped_) {
            if (epoch != generation_) {
                source.reset();
                epoch = generation_;
                stamps = {};
                counts = {};
                rejects = {};
            }
            if (addresses_ == Addresses{}) {
                condition_.wait(lock, [&] { return stopped_ || epoch != generation_; });
                continue;
            }
            if (!source) {
                if (steady_clock::now() < retry) {
                    condition_.wait_until(lock, retry, [&] { return stopped_ || epoch != generation_; });
                    continue;
                }
                lock.unlock();
                const int result = OpenNordicSource(source);
                if (result != open_error) {
                    ALOGI("Nordic shared IMU open=%d", result);
                    open_error = result;
                }
                lock.lock();
                if (result) retry = steady_clock::now() + std::chrono::seconds(3);
                continue;
            }
            for (unsigned i = 0; source && i < 2; ++i) {
                if (!addresses_[i]) continue;
                for (unsigned n = 0; n < 64; ++n) {
                    NordicImuSample sample;
                    const int rc = source->Read(i, NowNs(), sample);
                    if (rc == -EPIPE) {
                        source.reset();
                        retry = steady_clock::now() + std::chrono::seconds(1);
                        force_refresh_ = true;
                        Bind({});
                        condition_.notify_all();
                        break;
                    }
                    if (rc == -ENOTCONN) {
                        if (counts[i]) {
                            identities_[i] = {};
                            addresses_[i] = 0;
                            force_refresh_ = true;
                            condition_.notify_all();
                        }
                        break;
                    }
                    if (!rc || rc == -EAGAIN) break;
                    const auto now = NowNs();
                    ControllerImuPacket packet;
                    int error = rc < 0 ? rc : EncodeControllerImu(sample, addresses_[i], now, packet);
                    if (!error && packet.tracking_ns <= stamps[i]) error = -ESTALE;
                    if (error) {
                        if (++rejects[i] == 1 || rejects[i] % 5000 == 0)
                            ALOGW("Nordic IMU slot=%u reject=%d native_ns=%llu host_ns=%llu", i, error,
                                  (unsigned long long)(rc > 0 ? sample.stamp_ns : 0),
                                  (unsigned long long)now);
                        continue;
                    }
                    stamps[i] = packet.tracking_ns;
                    if (++counts[i] == 1 || counts[i] % 5000 == 0)
                        ALOGI("Nordic IMU slot=%u count=%llu native_ns=%llu lag_us=%llu", i,
                              (unsigned long long)counts[i], (unsigned long long)sample.stamp_ns,
                              (unsigned long long)((now - stamps[i]) / 1000));
                    for (const auto& s : motions_)
                        if (Selected(s->client, s->pid, packet.address)) s->Push(i, packet, epoch);
                    ControllerButtonPacket input;
                    if (EncodeButtons(sample, i, packet, input) == 0) {
                        if (!gateway_authoritative_.load()) {
                            for (const auto& s : inputs_)
                                if (Selected(s->client, s->pid, input.address))
                                    s->Push(i, input, epoch);
                        }
                        if (counts[i] == 1 || counts[i] % 5000 == 0)
                            ALOGI("Nordic input slot=%u decoded at=%llu", i, (unsigned long long)counts[i]);
                    } else if (counts[i] == 1 || counts[i] % 5000 == 0) {
                        ALOGW("Nordic input slot=%u invalid", i);
                    }
                }
            }
            condition_.wait_for(lock, motions_.empty() && inputs_.empty() ? std::chrono::milliseconds(20) : std::chrono::milliseconds(2));
        }
    }

    void Run() {
        NordicBindingState previous_stored{}, previous_live{};
        MetaPairedControllers latest;
        bool have_state = false;
        auto refresh_after = std::chrono::steady_clock::time_point::min();
        int last_error = 0;
        std::unique_lock lock(mutex_);
        while (!stopped_) {
            streams_.erase(std::remove_if(streams_.begin(), streams_.end(),
                    [](const auto& s) { return s->death->dead.load(); }), streams_.end());
            motions_.erase(std::remove_if(motions_.begin(), motions_.end(),
                    [](const auto& s) { return s->death->dead.load(); }), motions_.end());
            inputs_.erase(std::remove_if(inputs_.begin(), inputs_.end(),
                    [](const auto& s) { return s->death->dead.load(); }), inputs_.end());
            pose_streams_.erase(std::remove_if(pose_streams_.begin(), pose_streams_.end(),
                    [](const auto& s) { return s->death->dead.load(); }), pose_streams_.end());
            PruneOptional(0, nullptr);
            if (streams_.empty() && motions_.empty() && inputs_.empty()) {
                if (have_state && condition_.wait_for(lock, std::chrono::milliseconds(400),
                        [&] { return stopped_ || !streams_.empty() || !motions_.empty() || !inputs_.empty(); })) continue;
                have_state = false;
                Bind({});
                if (optional_.empty()) {
                    condition_.wait(lock, [&] {
                        return stopped_ || !streams_.empty() || !motions_.empty() ||
                               !inputs_.empty() || !optional_.empty();
                    });
                } else {
                    condition_.wait_for(lock, std::chrono::milliseconds(250));
                }
                continue;
            }
            const auto revision = revision_;
            if (force_refresh_) have_state = false;
            force_refresh_ = false;
            lock.unlock();
            NordicBindingState stored, live;
            int error = QueryNordicSlots(stored, live);
            const auto now = std::chrono::steady_clock::now();
            const bool changed = !error && (!have_state || last_error ||
                    now >= refresh_after || stored.slot_status != previous_stored.slot_status ||
                    live.slot_status != previous_live.slot_status);
            if (changed) {
                MetaPairedControllers observed;
                error = ReadControllerObservations(observed);
                NordicBindingState finished_stored, finished_live;
                if (!error) error = QueryNordicSlots(finished_stored, finished_live);
                if (!error && (stored.slot_status != finished_stored.slot_status ||
                               live.slot_status != finished_live.slot_status)) error = -EAGAIN;
                if (!error) {
                    if (latest.errors != observed.errors || !have_state) {
                        ALOGI("Nordic observed=%zu left_error=%d right_error=%d",
                              observed.size, observed.errors[0], observed.errors[1]);
                    }
                    for (size_t hand = 0; hand < observed.identities.size(); ++hand) {
                        if (observed.BatteryPending(hand) &&
                                (!have_state || !latest.BatteryPending(hand) ||
                                 latest.errors[hand] != observed.errors[hand]))
                            ALOGW("Nordic battery unavailable slot=%zu error=%d", hand, observed.errors[hand]);
                    }
                    (void)RememberControllerIdentities(observed);
                    latest = observed;
                    previous_stored = stored;
                    previous_live = live;
                    have_state = true;
                    refresh_after = now + std::chrono::seconds(
                            observed.errors[0] || observed.errors[1] ? 2 : 15);
                }
            }
            if (error && error != last_error) ALOGW("state stream: Nordic read failed (%d)", error);
            last_error = error;
            lock.lock();
            if (!force_refresh_) Bind(!error && have_state ? latest : MetaPairedControllers{});
            if (!force_refresh_ && !error && have_state && revision == revision_) {
                streams_.erase(std::remove_if(streams_.begin(), streams_.end(), [&](const auto& stream) {
                    if (stream->death->dead.load()) return true;
                    if (Publish(*stream, latest)) return false;
                    ALOGE("state stream: subscriber stopped draining its queue; subscription retired");
                    return true;
                }), streams_.end());
            }
            condition_.wait_for(lock, std::chrono::milliseconds(addresses_ != Addresses{} ? 100 : 300),
                    [&] { return stopped_ || force_refresh_ || revision_ != revision; });
        }
    }

    std::mutex mutex_;
    std::vector<std::shared_ptr<MotionStream>> motions_;
    std::vector<std::weak_ptr<StreamControl>> controls_;
    std::vector<std::shared_ptr<InputStream>> inputs_;
    std::vector<std::shared_ptr<PoseSubscription>> pose_streams_;
    std::vector<std::shared_ptr<OptionalSubscription>> optional_;
    ControllerInputBindings identities_{};
    Addresses addresses_{};
    uint64_t generation_ = 0;
    bool force_refresh_ = false;
    std::condition_variable condition_;
    std::vector<std::shared_ptr<Subscription>> streams_;
    uint64_t revision_ = 0;
    bool stopped_ = false;
    std::thread worker_, motion_;
    std::array<GatewayButtonState, 2> gateway_buttons_{};
    std::array<ControllerGatewayPose, 2> gateway_poses_{};
    std::array<uint64_t, 2> gateway_pose_updates_{};
    std::array<uint64_t, 2> gateway_pose_invalid_{};
    uint64_t gateway_event_rejects_ = 0;
    std::atomic<bool> gateway_authoritative_{false};
    std::unique_ptr<ControllerGatewayTransport> gateway_;
    std::unique_ptr<ControllerHeadReader> head_reader_;
    std::unique_ptr<QuestTrackingInjection> quest_injection_;
    std::mutex pose_mutex_;
    std::condition_variable pose_changed_;
    std::array<ControllerGatewayPose, 2> pose_mailbox_{};
    std::array<bool, 2> pose_mailbox_valid_{};
    std::array<bool, 2> pose_pending_{};
    std::array<uint64_t, 2> pose_failures_{};
    std::array<uint64_t, 2> identity_align_fallbacks_{};
    std::array<uint64_t, 2> aligned_samples_logged_{};
    std::array<uint64_t, 2> pose_input_logged_{};
    bool pose_stopped_ = false;
    std::thread pose_worker_;
};

StatePublisher& Publisher() {
    static StatePublisher instance;
    return instance;
}

template<class Descriptor, size_t N = 0>
android::status_t Prepare(const Parcel& request, Parcel* reply,
        uint32_t flags, const IBinder::TransactCallback& callback, uint32_t code = 0) {
    if (!reply || !callback || (flags & IBinder::FLAG_ONEWAY)) return android::BAD_TYPE;
    if (!request.enforceInterface(kProvider)) return android::PERMISSION_DENIED;
    size_t handle;
    const void* raw;
    auto status = request.readBuffer(sizeof(Descriptor), &handle, &raw);
    if (status != android::OK) return status;
    const auto& descriptor = *static_cast<const Descriptor*>(raw);
    status = android::hardware::readEmbeddedFromParcel(
            const_cast<Descriptor&>(descriptor), request, handle, 0);
    if (status != android::OK) return status;
    sp<IBinder> client;
    status = request.readNullableStrongBinder(&client);
    if (status != android::OK) return status;
    status = request.readBuffer(sizeof(meta::FmqConfig), &handle, &raw);
    if (status != android::OK) return status;
    const auto& config = *static_cast<const meta::FmqConfig*>(raw);
    status = android::hardware::readEmbeddedFromParcel(config.event_handle, request, handle, 0);
    if (status != android::OK) return status;

    meta::Result result = meta::Result::error;
    try {
        if constexpr (N > 0) {
            if constexpr (N == sizeof(ControllerPoseInput)) {
                result = code == 21
                    ? Publisher().SubscribePose(descriptor, client, config)
                    : Publisher().RegisterOptional<N>(code, descriptor, client, config);
            } else {
                result = Publisher().RegisterOptional<N>(code, descriptor, client, config);
            }
        } else {
            result = Publisher().Add(descriptor, client, config);
        }
        if (result != meta::Result::success)
            ALOGW("controller queue rejected quantum=%zu result=%u",
                  size_t(descriptor.getQuantum()), unsigned(result));
    } catch (const std::exception& failure) {
        ALOGE("state stream: %s", failure.what());
    }
    status = android::hardware::writeToParcel(Status::ok(), reply);
    if (status == android::OK) status = reply->writeUint32(static_cast<uint32_t>(result));
    if (status == android::OK) callback(*reply);
    return status;
}
}  // namespace

int ControllerProfileHand(uint64_t address, bool cms, uint8_t policy) {
    return Publisher().ProfileHand(address, cms, policy);
}

int ControllerAddressHand(uint64_t address) {
    return Publisher().AddressHand(address);
}

android::status_t OpenControllerStreamingClient(const Parcel& request, Parcel* reply,
        uint32_t flags, const IBinder::TransactCallback& callback) {
    if (!reply || !callback || (flags & IBinder::FLAG_ONEWAY)) return android::BAD_TYPE;
    if (!request.enforceInterface(kProvider)) return android::PERMISSION_DENIED;
    auto control = std::make_shared<StreamControl>();
    auto rc = request.readNullableStrongBinder(&control->client);
    if (rc != android::OK) return rc;
    if (!control->client || !control->client->remoteBinder()) return android::BAD_VALUE;
    control->pid = android::hardware::IPCThreadState::self()->getCallingPid();
    rc = control->client->linkToDeath(control->death);
    if (rc != android::OK) return rc;
    if (!Publisher().Attach(control)) return android::NO_MEMORY;
    const auto change = [control](uint32_t code, uint64_t address) {
        if (control->pid != android::hardware::IPCThreadState::self()->getCallingPid() ||
                control->death->dead.load()) return android::PERMISSION_DENIED;
        return Publisher().Change(*control, code, address) ? android::OK : android::BAD_VALUE;
    };
    const ControllerHaptic haptic = [](uint64_t address, int64_t duration_ns,
                                       float frequency_hz, float amplitude) {
        return Publisher().GatewayHaptic(address, duration_ns, frequency_hz, amplitude);
    };
    sp<IBinder> binder = CreateStreamingBinder(change, haptic);
    rc = android::hardware::writeToParcel(Status::ok(), reply);
    if (rc == android::OK) rc = reply->writeStrongBinder(binder);
    ALOGI("controller stream open pid=%d result=%d", control->pid, rc);
    if (rc == android::OK) callback(*reply);
    return rc;
}

android::status_t PrepareControllerStateStream(const Parcel& request, Parcel* reply,
        uint32_t flags, const IBinder::TransactCallback& callback) {
    return Prepare<Queue::Descriptor>(request, reply, flags, callback);
}

android::status_t PrepareControllerImuStream(const Parcel& request, Parcel* reply,
        uint32_t flags, const IBinder::TransactCallback& callback) {
    return Prepare<MotionQueue::Descriptor>(request, reply, flags, callback);
}

android::status_t PrepareControllerInputStream(const Parcel& request, Parcel* reply,
        uint32_t flags, const IBinder::TransactCallback& callback) {
    return Prepare<ButtonQueue::Descriptor>(request, reply, flags, callback);
}

android::status_t PrepareOptionalControllerStream(uint32_t code, const Parcel& request, Parcel* reply,
        uint32_t flags, const IBinder::TransactCallback& callback) {
    switch (code) {
        case 14: return Prepare<OptionalQueue<88>::Descriptor, 88>(request, reply, flags, callback, code);
        case 17: return Prepare<OptionalQueue<64>::Descriptor, 64>(request, reply, flags, callback, code);
        case 18: return Prepare<OptionalQueue<88>::Descriptor, 88>(request, reply, flags, callback, code);
        case 19: return Prepare<OptionalQueue<48>::Descriptor, 48>(request, reply, flags, callback, code);
        case 20: return Prepare<OptionalQueue<56>::Descriptor, 56>(request, reply, flags, callback, code);
        case 21: return Prepare<OptionalQueue<152>::Descriptor, 152>(request, reply, flags, callback, code);
        case 22: return Prepare<OptionalQueue<16>::Descriptor, 16>(request, reply, flags, callback, code);
        case 23: return Prepare<OptionalQueue<56>::Descriptor, 56>(request, reply, flags, callback, code);
        case 24: return Prepare<OptionalQueue<48>::Descriptor, 48>(request, reply, flags, callback, code);
        case 25: return Prepare<OptionalQueue<72>::Descriptor, 72>(request, reply, flags, callback, code);
        default: return android::BAD_TYPE;
    }
}
}  // namespace vrx
