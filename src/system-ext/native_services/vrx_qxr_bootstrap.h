#pragma once

#include <android/binder_auto_utils.h>
#include <span>
#include <string_view>
#include <sys/types.h>

namespace vrx {
// Implements the original SDK's native bootstrap protocol by forwarding real
// sockets through the retained Lenovo vendor AIDL services. No pose, image,
// calibration or successful hardware operation is synthesized here.
using ConnectQxrFd = int (*)(std::string_view component, int32_t protocol,
                             ndk::ScopedFileDescriptor& peer);
int ConnectOriginalQxrFd(std::string_view component, int32_t protocol,
                         ndk::ScopedFileDescriptor& peer);
ndk::SpAIBinder MakeQxrBootstrapBinder(std::span<const uid_t> callers,
                                      ConnectQxrFd connect = ConnectOriginalQxrFd);
inline constexpr char qxr_bootstrap_name[] = "com.qualcomm.qti.xrbootstrap.XRBootStrapService";
inline constexpr char qxr_bootstrap_descriptor[] = "com.qualcomm.qti.xrbootstrap.IXRBootStrapService";
} // namespace vrx
