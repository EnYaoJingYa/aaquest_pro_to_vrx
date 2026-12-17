#pragma once
#include "vrx_space_bridge.h"

namespace vrx {
// Internal frame only. A calibrated headset and both controller offsets
// must share a Lenovo origin. The Quest tracking service owns publication.
struct ControllerFrame {
    HeadObservation quest_head;
    HeadObservation lenovo_head;
    ControllerObservation lenovo_controller;
    XrTime last_measurement = 0;
    XrDuration maximum_age = 0;
    float quality = 0;
    uint32_t head_generation = 0;
    uint32_t controller_generation = 0;
    unsigned hand = 0;   // Nordic 0 left, 1 right
    unsigned plugin_type = 0; // Snapdragon InputDeviceType 2 left, 1 right
    bool connected = false;
};

// No cached transform across recenter, loss or reconnect. XrTimes must
// already refer to the same monotonic timeline. Clear pNext across IPC.
std::optional<ControllerObservation> AlignControllerToQuest(const ControllerFrame& frame);

// The caller owns the Spaces session and supplies an active action space
// pair per hand, plus Quest's head pose at the requested display time.
struct SpacesFrame {
    QuestStage floor{};
    std::array<std::optional<ControllerObservation>, 2> hands{};
};
XrResult ReadSpacesFrame(PFN_xrLocateSpace locate, PFN_xrGetReferenceSpaceBoundsRect bounds,
                         XrSession session, XrSpace view, XrSpace local, XrSpace stage,
                         const HeadObservation& quest, const std::array<ControllerSpaces, 2>& hands,
                         SpacesFrame& output);
} // namespace vrx
