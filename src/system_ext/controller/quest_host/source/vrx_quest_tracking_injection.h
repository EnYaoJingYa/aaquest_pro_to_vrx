#pragma once

#include <array>
#include <cstdint>
#include <memory>

#include "vrx_controller_pose_input.h"

namespace vrx {

// Publishes already-solved controller poses through Quest's existing
// TrackingDataInjectionService. The service delivers the result to Quest's
// CombinedControllerHost, which remains the owner of controller state,
// prediction, input integration and the game-facing interfaces.
class QuestTrackingInjection {
public:
    QuestTrackingInjection();
    ~QuestTrackingInjection();

    QuestTrackingInjection(const QuestTrackingInjection&) = delete;
    QuestTrackingInjection& operator=(const QuestTrackingInjection&) = delete;

    // The inputs use the same coordinate convention as the VRX gateway pose.
    // This method only queues the newest sample for the Binder worker.
    bool Submit(unsigned hand, uint64_t address, uint64_t target_ns, const ControllerPose& pose,
                const std::array<float, 3>& linear_velocity,
                const std::array<float, 3>& angular_velocity,
                const std::array<float, 3>& linear_acceleration);

    // Marks this hand stale. Quest expires the injected state on its own
    // monotonic deadline; no invalid pose is sent over Binder.
    void Invalidate(unsigned hand);

    void Stop();

private:
    class Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace vrx
