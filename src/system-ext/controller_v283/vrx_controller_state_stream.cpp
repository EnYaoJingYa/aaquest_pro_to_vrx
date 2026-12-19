#include "vrx_controller_state_stream.h"
#include "vrx_controller_selection.h"

#include "vrx_controller_paired.h"
#include "vrx_controller_nordic_query.h"
#include "vrx_controller_state_changes.h"
#include "vrx_meta_fmq_signal.h"

#include "vrx_controller_buttons.h"
#include <hwbinder/IPCThreadState.h>
#include <fmq/MessageQueue.h>
#include <hidl/HidlBinderSupport.h>
#include <log/log.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <deque>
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

struct StreamControl {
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
            if (wake) wake = signal.Wake();
            if (++dropped == 1 || dropped % 5000 == 0) Report("full");
            return;
        }
        wake = signal.Wake();
        if constexpr (is_input) {
            address[hand] = packet.address;
            previous[hand] = packet.controls;
            binding[hand] = generation;
        }
        auto n = ++written[hand];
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

class StatePublisher {
public:
    StatePublisher() : worker_([this] { Run(); }), motion_([this] { MotionLoop(); }) {}
    ~StatePublisher() {
        {
            std::lock_guard lock(mutex_);
            stopped_ = true;
        }
        condition_.notify_all();
        worker_.join();
        motion_.join();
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

    bool Change(StreamControl& control, uint32_t code, uint64_t address) {
        std::lock_guard lock(mutex_);
        if (code == 2) return control.selection.CanQuery(address);
        if (code == 1) control.selection.Dispose();
        else if (!control.selection.Set(address, code == 3)) return false;
        ++revision_;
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
            ALOGI("%s prepare pid=%d capacity=%zu", s->label, s->pid, s->queue->getQuantumCount());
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
        Addresses next{};
        for (size_t i = 0; i < observations.size; ++i) {
            const auto& record = observations.controllers[i];
            unsigned hand = (record.capabilities & 0x10) ? 1 : 0;
            if (record.connected && !observations.errors[hand]) next[hand] = record.address;
        }
        if (addresses_ == next) return;
        addresses_ = next;
        ++generation_;
        condition_.notify_all();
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
                        for (const auto& s : inputs_)
                            if (Selected(s->client, s->pid, input.address)) s->Push(i, input, epoch);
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
    std::vector<std::shared_ptr<OptionalSubscription>> optional_;
    Addresses addresses_{};
    uint64_t generation_ = 0;
    bool force_refresh_ = false;
    std::condition_variable condition_;
    std::vector<std::shared_ptr<Subscription>> streams_;
    uint64_t revision_ = 0;
    bool stopped_ = false;
    std::thread worker_, motion_;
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
        if constexpr (N > 0)
            result = Publisher().RegisterOptional<N>(code, descriptor, client, config);
        else
            result = Publisher().Add(descriptor, client, config);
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
    sp<IBinder> binder = CreateStreamingBinder(change);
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
