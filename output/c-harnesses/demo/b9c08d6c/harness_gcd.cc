// Production-target harness for gcd.
//
// This file is the design target the orchestrator emits for downstream
// consumers with a fuzztest toolchain (Linux + clang + Bazel/CMake).
// The current bootstrap pipeline does NOT compile or run this file —
// pbt_gcd.py is what actually exercises the C function.
//
// To activate this on a Linux box:
//   apt install clang
//   bazel run :gcd_fuzz --config=fuzztest \
//       --copt=-fsanitize=address,undefined
//
// UB-free domain: same as pbt_gcd.py — i32 inputs avoiding INT32_MIN to
// prevent signed-negation overflow in gcd().

#include <cstdint>
#include <climits>

#include "fuzztest/fuzztest.h"
#include "gtest/gtest.h"

extern "C" int32_t gcd(int32_t a, int32_t b);

namespace gcd_demo {

void GcdCommutative(int32_t a, int32_t b) {
    EXPECT_EQ(gcd(a, b), gcd(b, a));
}
FUZZ_TEST(GcdSuite, GcdCommutative)
    .WithDomains(fuzztest::InRange<int32_t>(INT32_MIN + 1, INT32_MAX),
                 fuzztest::InRange<int32_t>(INT32_MIN + 1, INT32_MAX));

void GcdNonNegative(int32_t a, int32_t b) {
    EXPECT_GE(gcd(a, b), 0);
}
FUZZ_TEST(GcdSuite, GcdNonNegative)
    .WithDomains(fuzztest::InRange<int32_t>(INT32_MIN + 1, INT32_MAX),
                 fuzztest::InRange<int32_t>(INT32_MIN + 1, INT32_MAX));

void GcdDividesBoth(int32_t a, int32_t b) {
    int32_t g = gcd(a, b);
    if (g == 0) {
        EXPECT_EQ(a, 0);
        EXPECT_EQ(b, 0);
    } else {
        EXPECT_EQ(a % g, 0);
        EXPECT_EQ(b % g, 0);
    }
}
FUZZ_TEST(GcdSuite, GcdDividesBoth)
    .WithDomains(fuzztest::InRange<int32_t>(INT32_MIN + 1, INT32_MAX),
                 fuzztest::InRange<int32_t>(INT32_MIN + 1, INT32_MAX));

void GcdIdentityAtZero(int32_t a) {
    int64_t expected = a < 0 ? -(int64_t)a : (int64_t)a;
    EXPECT_EQ((int64_t)gcd(a, 0), expected);
}
FUZZ_TEST(GcdSuite, GcdIdentityAtZero)
    .WithDomains(fuzztest::InRange<int32_t>(INT32_MIN + 1, INT32_MAX));

}  // namespace gcd_demo
