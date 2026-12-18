#include "imu_rotation_exact.h"
extern "C" bool verify_imu_rotation(const vrx::Rotation* mat, const std::array<double,3>* input, std::array<float,3>* out) { if(!vrx::ProperRotation(*mat)) return false; *out=vrx::Rotate(*mat,*input); return true; }
