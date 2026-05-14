/*
 * Demo target: Euclidean GCD on int32.
 *
 * Pure function, no allocation, no mutation of inputs, no IO.
 *
 * Domain: inputs MUST satisfy a, b in [INT32_MIN+1, INT32_MAX] to avoid
 * the well-known C UB on -INT32_MIN. The negation step relies on this.
 *
 * On inputs where one or both args are zero, gcd(0, 0) = 0 by convention
 * (matches Python's math.gcd and Lean's Nat.gcd semantics).
 *
 * Complexity: O(log min(|a|, |b|))
 */

#include <stdint.h>

int32_t gcd(int32_t a, int32_t b) {
    if (a < 0) a = -a;
    if (b < 0) b = -b;
    while (b != 0) {
        int32_t t = b;
        b = a % b;
        a = t;
    }
    return a;
}
