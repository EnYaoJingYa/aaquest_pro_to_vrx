#include "composed_exposure.h"
extern "C" int verify_composed_exposure(const vrx::meta::ExposureGainSettings* in, const std::array<vrx::NativeCameraLimits,2>* limits, vrx::QvrNativeExposureGain* out, size_t n) { return vrx::ComposeExposure(*in,*limits,std::span(out,n)); }
