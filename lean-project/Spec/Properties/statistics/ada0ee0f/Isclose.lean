/-
Function: math.isclose
Source: paper/results/statistics/aux_files/ada0ee0f/test_statistics_properties.py
Package: statistics
Call ID: ada0ee0f

Translation notes:
- Python signature: math.isclose(a, b, *, rel_tol=1e-09, abs_tol=0.0) -> bool
- Lean signature: Isclose (a b relTol absTol : Float) : Bool
  (Python keyword-only rel_tol/abs_tol become positional; caller supplies both)
- Algorithmic equivalence: mirrors CPython mathmodule.c isclose():
    1. a == b  → True  (handles exact equality and ±inf == ±inf)
    2. diff = |a - b|; True iff diff ≤ |rel_tol·b| ∨ diff ≤ |rel_tol·a| ∨ diff ≤ abs_tol
  The infinity-shortcut (step 2 in CPython: isinf → False) is omitted because
  the oracle strategy restricts inputs to min_value=-1e10 .. max_value=1e10,
  allow_infinity=False, so the branch is unreachable on the strategy domain.
- Omitted features: ValueError on negative tolerances (not reachable from strategy)
- Confidence: full

Termination:
  strategy: structural
  python_origin: builtin_call

complexity_from_docstring: null

Two-tier float choice:
  tier: IeeeFloat
  rationale: math.isclose is specifically about IEEE-754 runtime closeness
             (the property uses it as a float-tolerance check, not a
             mathematical-real predicate); the strategy filters NaN/inf
             so IeeeFloat semantics are appropriate.
-/

import Spec.Common

namespace Spec.Properties.statistics.ada0ee0f

open Spec

/-- Behavioural translation of Python's `math.isclose(a, b, rel_tol, abs_tol)`.

    Returns true iff:
      • a == b  (exact IEEE-754 equality, short-circuits for equal infinities), OR
      • |a-b| ≤ |rel_tol·b|  OR  |a-b| ≤ |rel_tol·a|  OR  |a-b| ≤ abs_tol.

    The strategy domain is finite non-NaN floats; the infinity shortcut present
    in CPython is omitted (unreachable on the strategy domain, documented above). -/
def Isclose (a b relTol absTol : Float) : Bool :=
  if a == b then true
  else
    let diff := Float.abs (a - b)
    if diff <= Float.abs (relTol * b) then true
    else if diff <= Float.abs (relTol * a) then true
    else if diff <= absTol then true
    else false

-- @theorem_type: pbt_mined
/-- Every finite non-NaN float is close to itself under any tolerances. -/
theorem Isclose_refl (a relTol absTol : Float) (hNaN : a.isNaN = false) :
    Isclose a a relTol absTol = true := by
  sorry -- HOLE: proof omitted by design; see lean-project/README.md

-- @theorem_type: algebraic
/-- Isclose is symmetric in its two primary arguments. -/
theorem Isclose_comm (a b relTol absTol : Float) :
    Isclose a b relTol absTol = Isclose b a relTol absTol := by
  sorry -- HOLE: proof omitted by design; see lean-project/README.md

-- @theorem_type: algebraic
/-- When abs_tol ≥ 0 and rel_tol ≥ 0, weakening tolerances cannot turn
    a close pair into a non-close pair. -/
theorem Isclose_monotone_tol (a b relTol absTol relTol' absTol' : Float)
    (hr : relTol ≤ relTol') (ha : absTol ≤ absTol')
    (h : Isclose a b relTol absTol = true) :
    Isclose a b relTol' absTol' = true := by
  sorry -- HOLE: proof omitted by design; see lean-project/README.md

end Spec.Properties.statistics.ada0ee0f
