// Manual, bounded observation of an already-running S1154 receiver.
#include "vrx_receiver_clock.h"
#include <dlfcn.h>
#include <inttypes.h>
#include <linux/ashmem.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

namespace {
using GetMemory = void (*)(int*, int*);
constexpr uint64_t kSession = 1;  // exactly one mapping for the lifetime of the process

bool valid_region(int fd, int size) {
    struct stat st{};
    if (size != kVrxNordicBytes || fstat(fd, &st) != 0) return false;
    if (S_ISREG(st.st_mode)) return st.st_size == size;
    return S_ISCHR(st.st_mode) && ioctl(fd, ASHMEM_GET_SIZE) == size;
}

struct Channel {
    VrxNordicCursor cursor{};
    int error = kBusy;
    uint32_t count = 0;
    uint64_t first = 0, last = 0, max_age = 0;
    uint32_t early = 0, deferred = 0;
    uint64_t largest_gap = 0;
    uint32_t initial_buttons = 0, changed_buttons = 0, initial_touches = 0, changed_touches = 0;
    uint32_t battery = 0;
    float minimum[4]{}, maximum[4]{};
    double gyro_sum[3]{}, accel_sum[3]{};
    float gyro_min[3]{}, gyro_max[3]{}, accel_min[3]{}, accel_max[3]{};
    uint32_t printed = 0;
    bool samples = false;

    void poll(const void* base, uint32_t number, const VrxReceiverClock& clock) {
        if (error == kBusy)
            error = vrx_open_nordic(base, kVrxNordicBytes, kSession, number, &cursor, &clock);
        if (error != kOk) return;
        // Bound the work per channel even if the producer advances continuously.
        for (int i = 0; i < 64; ++i) {
            VrxNordicObservation sample{};
            const auto previous = last;
            const int result = vrx_next_nordic(base, kVrxNordicBytes, kSession, &cursor, &sample, &clock);
            if (result == kBeforeStart) { ++early; continue; }
            if (result == kBusy) { ++deferred; break; }
            if (result == kNoSample) break;
            if (result != kOk) {
                error = result;
                break;
            }
            if (count == 0) {
                first = sample.receiver_ns;
                initial_buttons = sample.buttons;
                initial_touches = sample.touches;
            } else if (sample.receiver_ns - previous > largest_gap) {
                largest_gap = sample.receiver_ns - previous;
            }
            last = sample.receiver_ns;
            if (clock.after_ns > last && clock.after_ns - last > max_age)
                max_age = clock.after_ns - last;
            changed_buttons |= initial_buttons ^ sample.buttons;
            changed_touches |= initial_touches ^ sample.touches;
            battery = sample.battery;
            for (unsigned axis = 0; axis < 4; ++axis) {
                float value = sample.analog[axis];
                if (!count || value < minimum[axis]) minimum[axis] = value;
                if (!count || value > maximum[axis]) maximum[axis] = value;
            }
            for (unsigned axis = 0; axis < 3; ++axis) {
                if (!count) {
                    gyro_min[axis] = gyro_max[axis] = sample.gyro[axis];
                    accel_min[axis] = accel_max[axis] = sample.accel[axis];
                } else {
                    if (sample.gyro[axis] < gyro_min[axis]) gyro_min[axis] = sample.gyro[axis];
                    if (sample.gyro[axis] > gyro_max[axis]) gyro_max[axis] = sample.gyro[axis];
                    if (sample.accel[axis] < accel_min[axis]) accel_min[axis] = sample.accel[axis];
                    if (sample.accel[axis] > accel_max[axis]) accel_max[axis] = sample.accel[axis];
                }
                gyro_sum[axis] += sample.gyro[axis];
                accel_sum[axis] += sample.accel[axis];
            }
            if (samples && printed < 8) {
                printf("sample channel=%u side=%c receiver_ns=%" PRIu64
                       " gyro=%g,%g,%g accel=%g,%g,%g buttons=%#x battery=%u\n",
                       number, static_cast<int>(vrx_nordic_side(number)),
                       sample.receiver_ns, sample.gyro[0], sample.gyro[1], sample.gyro[2],
                       sample.accel[0], sample.accel[1], sample.accel[2],
                       sample.buttons, sample.battery);
                ++printed;
            }
            ++count;
        }
    }
};

int observe(const void* base, bool samples) {
    Channel channels[2];
    for (auto& channel : channels) channel.samples = samples;
    timespec start{}, now{};
    if (clock_gettime(CLOCK_MONOTONIC, &start)) return 2;
    do {
        VrxReceiverClock clock{};
        if (!vrx_sample_receiver_clock(clock)) return 2;
        for (unsigned i = 0; i < 2; ++i) channels[i].poll(base, i, clock);
        usleep(2000);
        if (clock_gettime(CLOCK_MONOTONIC, &now)) return 2;
    } while ((now.tv_sec - start.tv_sec)*1000000000LL + now.tv_nsec - start.tv_nsec < 3000000000LL);
    bool errors = false;
    for (unsigned i = 0; i < 2; ++i) {
        const auto& c = channels[i];
        printf("channel=%u hal_side=%c status=%d samples=%u receiver_span_ns=%" PRIu64
               " max_gap_ns=%" PRIu64 "\n", i, static_cast<int>(vrx_nordic_side(i)),
               c.error ? c.error : (c.count ? kOk : kNoSample),
               c.count, c.count ? c.last - c.first : 0, c.largest_gap);
        printf("channel=%u boot_minus_mono_ns=%" PRIu64 " max_batch_age_ns=%" PRIu64
               " pre_session=%u deferred=%u\n", i, c.cursor.offset_ns, c.max_age, c.early, c.deferred);
        errors |= c.error != kOk;
        if (c.count) {
            printf("channel=%u changed_buttons=%#x changed_touches=%#x battery_raw=%u",
                   i, c.changed_buttons, c.changed_touches, c.battery);
            for (unsigned axis = 0; axis < 4; ++axis)
                printf(" analog%u=%g..%g", axis, c.minimum[axis], c.maximum[axis]);
            putchar('\n');
            if (samples) {
                const double n = c.count;
                printf("channel=%u imu_mean gyro=%g,%g,%g accel=%g,%g,%g\n",
                       i, c.gyro_sum[0]/n, c.gyro_sum[1]/n, c.gyro_sum[2]/n,
                       c.accel_sum[0]/n, c.accel_sum[1]/n, c.accel_sum[2]/n);
                printf("channel=%u imu_range gyro=%g..%g,%g..%g,%g..%g "
                       "accel=%g..%g,%g..%g,%g..%g\n", i,
                       c.gyro_min[0], c.gyro_max[0], c.gyro_min[1], c.gyro_max[1],
                       c.gyro_min[2], c.gyro_max[2], c.accel_min[0], c.accel_max[0],
                       c.accel_min[1], c.accel_max[1], c.accel_min[2], c.accel_max[2]);
            }
        }
    }
    if (errors) return 3;
    return channels[0].count || channels[1].count ? 0 : 4;
}
}  // namespace

int main(int argc, char** argv) {
    bool samples = false;
    if (argc > 2) {
        fprintf(stderr, "usage: %s [--samples]\n", argv[0]);
        return 2;
    }
    if (argc == 2) {
        if (strcmp(argv[1], "--samples") != 0) {
            fprintf(stderr, "usage: %s [--samples]\n", argv[0]);
            return 2;
        }
        samples = true;
    }
    // Bound lookup even when the HIDL service is missing. Do not restart it.
    alarm(8);
    void* client = dlopen("hal_nordic_client.so", RTLD_NOW | RTLD_LOCAL);
    if (!client) {
        fprintf(stderr, "Nordic client unavailable: %s\n", dlerror());
        return 1;
    }
    auto get = reinterpret_cast<GetMemory>(dlsym(client, "hal_nordic_client_get_memory"));
    if (!get) {
        fprintf(stderr, "Nordic shared memory interface unavailable\n");
        return 1;
    }
    int fd = -1, bytes = 0;
    get(&fd, &bytes);
    if (fd < 0 || !valid_region(fd, bytes)) {
        if (fd >= 0) close(fd);
        fprintf(stderr, "Nordic memory unavailable or invalid, reported bytes=%d\n", bytes);
        return 1;
    }
    void* base = mmap(nullptr, bytes, PROT_READ, MAP_SHARED, fd, 0);
    close(fd);
    if (base == MAP_FAILED) {
        fprintf(stderr, "Nordic read-only mapping failed\n");
        return 1;
    }
    const int result = observe(base, samples);
    munmap(base, bytes);
    return result;
}
