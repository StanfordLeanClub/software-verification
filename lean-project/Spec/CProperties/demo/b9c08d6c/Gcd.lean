/-
Function: demo/gcd
Source: c-targets/demo/gcd.c
Library: demo
Call ID: b9c08d6c

Translation notes:
- C signature: int32_t gcd(int32_t a, int32_t b);
- Lean signature: Gcd (a b : CInt32) : CInt32
- Algorithmic equivalence: mirrors the C euclidean loop
    1. if a < 0 then a := -a
    2. if b < 0 then b := -b
    3. while b != 0: (a, b) := (b, a % b)
    4. return a
- The C `int32_t` arguments are translated to Lean's CInt32 (= Int32),
  preserving wraparound semantics. This is the IEEE-overflow tier; the
  MathInt tier was rejected because the C function's `-a` step depends on
  signed-int wraparound for INT32_MIN (which the strategy nonetheless
  excludes — see UB constraints below).
- The result is non-negative for all UB-free inputs.

Termination:
  strategy: partial
  rationale: The Euclidean loop terminates on natural-numbers-with-zero
             by the standard measure (the second argument strictly
             decreases each iteration after the first), but proving this
             for CInt32 without a Mathlib lemma chain is non-trivial.
             `partial def` is the corpus-quality-downgrade escape hatch
             per Spec.Common's termination convention.
  c_origin: bounded_loop

complexity_from_docstring: O(log min(|a|, |b|))

UB constraints honored:
  - signed-integer overflow on negation: inputs in [INT32_MIN+1, INT32_MAX]
  - division by zero in `a % b`: guarded by the while condition `b != 0`

fixed_width_choice: c_int32
  rationale: the property buckets are about the C runtime function; the
             strategy excludes INT32_MIN so the only overflow site (`-a`
             when `a = INT32_MIN`) is unreachable, and the rest of the
             arithmetic is within range for any int32 input.
-/

import Spec.Common
import Spec.CCommon

namespace Spec.CProperties.demo.b9c08d6c

open Spec.C

/-- Behavioural translation of the C `gcd(int32_t, int32_t)` function.

    Returns the greatest common divisor as a non-negative `CInt32`.

    Marked `partial` because the Euclidean loop's termination measure
    (the second arg strictly decreases after one iteration) is provable
    but unproven in this corpus — see termination annotation in the
    leading comment. -/
partial def Gcd (a b : CInt32) : CInt32 :=
  let a := if a < 0 then -a else a
  let b := if b < 0 then -b else b
  let rec loop (a b : CInt32) : CInt32 :=
    if b == 0 then a else loop b (a % b)
  loop a b

-- @theorem_type: algebraic
/-- gcd is commutative on its two arguments. -/
theorem Gcd_comm (a b : CInt32) : Gcd a b = Gcd b a := by
  sorry -- HOLE: proof omitted by design; see lean-project/README.md

-- @theorem_type: pbt_mined
/-- gcd returns a non-negative value for every UB-free input. -/
theorem Gcd_non_negative (a b : CInt32) (ha : a ≠ Int32.minValue) (hb : b ≠ Int32.minValue) :
    Gcd a b ≥ 0 := by
  sorry -- HOLE: proof omitted by design

-- @theorem_type: algebraic
/-- gcd(a, 0) returns the absolute value of a (for non-INT32_MIN a). -/
theorem Gcd_identity_at_zero (a : CInt32) (ha : a ≠ Int32.minValue) :
    Gcd a 0 = (if a < 0 then -a else a) := by
  sorry -- HOLE: proof omitted by design

end Spec.CProperties.demo.b9c08d6c
