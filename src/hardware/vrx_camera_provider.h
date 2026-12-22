#pragma once

#include "vrx_camera_abi.h"

namespace vrx {

// Creates the single Quest ICameraProvider backed by the S1154 QVR service.
// Hardware characteristics are queried lazily on the first calibration or
// configuration request so registration does not depend on late_start HALs.
android::sp<vendor::oculus::hardware::sensors::V1_0::ICameraProvider>
createVrxCameraProvider();
}  // namespace vrx
