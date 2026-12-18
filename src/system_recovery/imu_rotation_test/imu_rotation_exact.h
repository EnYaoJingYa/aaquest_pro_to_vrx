#pragma once
#include <array>
#include <cmath>
#include <limits>
#include <numeric>
#include <cstddef>
namespace vrx {
using Rotation = std::array<double, 9>;
bool ProperRotation(const Rotation& matrix) {
    constexpr double tolerance = 1e-6;
    for (size_t row = 0; row < 3; ++row) {
        const auto first = matrix.begin() + 3 * row;
        for (size_t column = 0; column <= row; ++column) {
            const double product = std::inner_product(first, first + 3,
                                                      matrix.begin() + 3 * column, 0.0);
            if (!std::isfinite(product) || std::abs(product - (row == column)) > tolerance)
                return false;
        }
    }
    const double determinant = matrix[0] * (matrix[4] * matrix[8] - matrix[5] * matrix[7]) -
        matrix[1] * (matrix[3] * matrix[8] - matrix[5] * matrix[6]) +
        matrix[2] * (matrix[3] * matrix[7] - matrix[4] * matrix[6]);
    return std::abs(determinant - 1.0) <= tolerance;
}


std::array<float, 3> Rotate(const Rotation& matrix, const std::array<double, 3>& sample) {
    std::array<float, 3> result{};
    for (size_t i = 0; i < result.size(); ++i) {
        const double value = std::inner_product(sample.begin(), sample.end(), matrix.begin() + 3 * i, 0.0);
        result[i] = std::abs(value) <= std::numeric_limits<float>::max()
            ? static_cast<float>(value) : std::numeric_limits<float>::quiet_NaN();
    }
    return result;
}

}
