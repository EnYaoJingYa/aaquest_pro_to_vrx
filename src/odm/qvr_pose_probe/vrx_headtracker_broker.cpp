#include <android/binder_auto_utils.h>
#include <android/binder_ibinder.h>
#include <android/binder_parcel.h>
#include <dlfcn.h>
#include <linux/ashmem.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>

#include <cerrno>
#include <condition_variable>
#include <cstdio>
#include <mutex>

#include "vrx_headtracker_broker.h"

namespace vrx {
namespace {

constexpr char service_name[] = "oculus.internal.tracking.IMemoryBrokerService/default";
constexpr char tracking_service[] = "oculus.internal.tracking.ITrackingService/default";
constexpr char service_descriptor[] = "oculus.internal.tracking.IMemoryBrokerService";
constexpr char callback_descriptor[] = "oculus.internal.tracking.IMemoryBrokerClient";
constexpr transaction_code_t register_region = 3;
constexpr transaction_code_t on_memory_reallocation = 1;
constexpr int8_t head_tracker_type = 13;
constexpr int32_t head_tracker_size = QuestHeadRegion::size;
constexpr uid_t system_uid = 1000;

struct Mapping {
    std::mutex lock;
    std::condition_variable changed;
    std::optional<QvrMetaHeadPublisher> publisher;
    void* base = MAP_FAILED;
    size_t length = 0;
    size_t offset = 0;
    dev_t device = 0;
    ino_t inode = 0;
    bool closed = false;

    // Called with lock held, while readers can still observe invalidation.
    void Release() {
        if (publisher) {
            publisher->Invalidate();
            publisher.reset();
            munmap(base, length);
            base = MAP_FAILED;
        }
    }
};

using MappingOwner = std::shared_ptr<Mapping>;

size_t SharedRegionSize(int fd, const struct stat& info) {
    if (S_ISREG(info.st_mode)) {
        return info.st_size > 0 ? static_cast<size_t>(info.st_size) : 0;
    }
    if (!S_ISCHR(info.st_mode)) {
        return 0;
    }
    // The VRX vendor namespace does not export libandroid. Use the kernel's
    // size query for ashmem; memfd reports its length through fstat above.
    const int size = TEMP_FAILURE_RETRY(ioctl(fd, ASHMEM_GET_SIZE, nullptr));
    return size > 0 ? static_cast<size_t>(size) : 0;
}

binder_status_t OnMemoryReallocation(AIBinder* binder, transaction_code_t code,
                                     const AParcel* input, AParcel* output) {
    if (code != on_memory_reallocation) {
        return STATUS_UNKNOWN_TRANSACTION;
    }
    if (AIBinder_getCallingUid() != system_uid) {
        return STATUS_PERMISSION_DENIED;
    }
    const auto* owner = static_cast<const MappingOwner*>(AIBinder_getUserData(binder));
    if (!owner) {
        return STATUS_BAD_VALUE;
    }
    int32_t present = 0;
    int32_t parcel_size = 0;
    if (AParcel_readInt32(input, &present) != STATUS_OK || present != 1
            || AParcel_readInt32(input, &parcel_size) != STATUS_OK || parcel_size < 16) {
        return STATUS_BAD_VALUE;
    }
    int fd = -1;
    if (AParcel_readParcelFileDescriptor(input, &fd) != STATUS_OK || fd < 0) {
        return STATUS_BAD_VALUE;
    }
    ndk::ScopedFileDescriptor allocation(fd);
    int32_t mapping_size = 0;
    int32_t region_size = 0;
    int32_t region_offset = 0;
    struct stat info{};
    if (AParcel_readInt32(input, &mapping_size) != STATUS_OK
            || AParcel_readInt32(input, &region_size) != STATUS_OK
            || AParcel_readInt32(input, &region_offset) != STATUS_OK
            || region_size != head_tracker_size || region_offset < 0
            || region_offset % alignof(uint32_t) != 0
            || mapping_size < region_size || region_offset > mapping_size - region_size
            || fstat(fd, &info) != 0 || static_cast<size_t>(mapping_size) > SharedRegionSize(fd, info)) {
        return STATUS_BAD_VALUE;
    }
    auto& mapping = **owner;
    const auto length = static_cast<size_t>(mapping_size);
    const auto offset = static_cast<size_t>(region_offset);
    std::lock_guard guard(mapping.lock);
    if (mapping.closed) {
        return STATUS_DEAD_OBJECT;
    }
    const bool same_backing = mapping.publisher && S_ISREG(info.st_mode) && mapping.device == info.st_dev &&
                              mapping.inode == info.st_ino && mapping.length == length &&
                              mapping.offset == offset;
    if (!same_backing) {
        void* base = mmap(nullptr, length, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        if (base == MAP_FAILED) {
            return errno == EACCES ? STATUS_PERMISSION_DENIED : STATUS_NO_MEMORY;
        }
        mapping.Release();
        mapping.base = base;
        mapping.length = length;
        mapping.offset = offset;
        mapping.device = info.st_dev;
        mapping.inode = info.st_ino;
        mapping.publisher.emplace(static_cast<std::byte*>(base) + offset);
        mapping.changed.notify_all();
    }
    return AParcel_writeStatusHeader(output, ndk::ScopedAStatus::ok().get());
}

void* CreateMappingOwner(void* state) {
    return new MappingOwner(*static_cast<MappingOwner*>(state));
}

void DestroyMappingOwner(void* state) { delete static_cast<MappingOwner*>(state); }
void* EmptyOwner(void*) { return nullptr; }
void EmptyDestroy(void*) {}

}  // namespace

struct QuestHeadBroker::Impl {
    MappingOwner mapping = std::make_shared<Mapping>();
    ndk::SpAIBinder broker;
    ndk::SpAIBinder callback;
};

QuestHeadBroker::QuestHeadBroker() : impl_(std::make_unique<Impl>()) {}

QuestHeadBroker::~QuestHeadBroker() {
    auto& mapping = *impl_->mapping;
    std::lock_guard guard(mapping.lock);
    mapping.closed = true;
    mapping.Release();
}

int QuestHeadBroker::Register() {
    if (impl_->broker.get()) {
        return -EALREADY;
    }
    // These entry points belong to the installed platform Binder library.
    using CheckService = AIBinder* (*)(const char*);
    using StartThreadPool = void (*)();
    const auto check = reinterpret_cast<CheckService>(dlsym(RTLD_DEFAULT, "AServiceManager_checkService"));
    const auto start_threads = reinterpret_cast<StartThreadPool>(dlsym(RTLD_DEFAULT, "ABinderProcess_startThreadPool"));
    if (!check || !start_threads) {
        return -ENOSYS;
    }
    ndk::SpAIBinder running_tracker(check(tracking_service));
    if (running_tracker.get()) {
        return -EBUSY;
    }

    ndk::SpAIBinder service(check(service_name));
    if (!service.get()) {
        return -ENOENT;
    }
    static AIBinder_Class* service_class = AIBinder_Class_define(
        service_descriptor, EmptyOwner, EmptyDestroy, OnMemoryReallocation);
    static AIBinder_Class* callback_class = AIBinder_Class_define(
        callback_descriptor, CreateMappingOwner, DestroyMappingOwner, OnMemoryReallocation);
    if (!AIBinder_associateClass(service.get(), service_class)) {
        return -EPROTO;
    }
    ndk::SpAIBinder callback(AIBinder_new(callback_class, &impl_->mapping));
    if (!callback.get()) {
        return -ENOMEM;
    }
    static std::once_flag pool_started;
    std::call_once(pool_started, start_threads);

    ndk::ScopedAParcel request;
    ndk::ScopedAParcel reply;
    binder_status_t status = AIBinder_prepareTransaction(service.get(), request.getR());
    if (status == STATUS_OK) {
        status = AParcel_writeStrongBinder(request.get(), callback.get());
    }
    if (status == STATUS_OK) {
        status = AParcel_writeByte(request.get(), head_tracker_type);
    }
    if (status == STATUS_OK) {
        status = AParcel_writeInt32(request.get(), head_tracker_size);
    }
    if (status == STATUS_OK) {
        status = AIBinder_transact(service.get(), register_region, request.getR(), reply.getR(), 0);
    }
    if (status != STATUS_OK) {
        return status;
    }
    ndk::ScopedAStatus result;
    status = AParcel_readStatusHeader(reply.get(), result.getR());
    if (status != STATUS_OK) {
        return status;
    }
    if (!result.isOk()) {
        std::fprintf(stderr, "head_tracker_registration_exception=%d\n", result.getExceptionCode());
        return -EIO;
    }
    impl_->broker = std::move(service);
    impl_->callback = std::move(callback);
    return 0;
}

bool QuestHeadBroker::WaitForAllocation(std::chrono::milliseconds timeout) {
    auto& mapping = *impl_->mapping;
    std::unique_lock guard(mapping.lock);
    return mapping.changed.wait_for(guard, timeout, [&] { return mapping.publisher.has_value(); });
}

bool QuestHeadBroker::Ping() {
    if (!impl_->broker.get() || AIBinder_ping(impl_->broker.get()) != STATUS_OK) {
        TrackingLost();
        return false;
    }
    return true;
}

int QuestHeadBroker::Publish(const QvrHeadSample& sample, const QvrMetaFrame& frame,
                             uint64_t now_monotonic_ns, uint64_t max_age_ns) {
    auto& mapping = *impl_->mapping;
    std::lock_guard guard(mapping.lock);
    return mapping.publisher ? mapping.publisher->Update(sample, frame, now_monotonic_ns, max_age_ns)
                             : -ENXIO;
}

void QuestHeadBroker::TrackingLost() {
    auto& mapping = *impl_->mapping;
    std::lock_guard guard(mapping.lock);
    if (mapping.publisher) {
        mapping.publisher->Invalidate();
    }
}

}  // namespace vrx

#ifdef VRX_HEADTRACKER_BROKER_PROBE
int main() {
    vrx::QuestHeadBroker broker;
    const int result = broker.Register();
    if (result != 0) {
        std::fprintf(stderr, "head_tracker_registration_error=%d\n", result);
        return 1;
    }
    const bool mapped = broker.WaitForAllocation(std::chrono::milliseconds(1500));
    const bool alive = broker.Ping();
    std::printf("head_tracker_mapping_retained=%d broker_alive=%d\n", mapped, alive);
    return mapped && alive ? 0 : 2;
}
#endif
