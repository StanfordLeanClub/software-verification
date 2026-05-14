/-
C-specific translation conventions for the C→Lean corpus.

Sister module to `Spec.Common` (which targets Python). Every per-function
file under `Spec/CProperties/` imports this module and reuses the type
aliases and conventions below.

Read `lean-project/README.md` for the holes (semantic gap between C and
Lean, UB policy, oracle policy, IEEE-754 semantics, pointer/mutation
handling) that shape everything here.
-/

import Spec.Common

namespace Spec.C

/-! ### Fixed-width integer aliases

The convention is:

* `int8_t`, `uint8_t`   ↦ `CInt8`, `CUInt8`
* `int16_t`, `uint16_t` ↦ `CInt16`, `CUInt16`
* `int32_t`, `uint32_t` ↦ `CInt32`, `CUInt32`
* `int64_t`, `uint64_t` ↦ `CInt64`, `CUInt64`
* `size_t`              ↦ `CSize`
* `double`              ↦ `CDouble` (= Lean `Float`, IEEE-754 binary64)
* `float`               ↦ `CFloat`  (currently approximated as `Float`)

For properties about mathematical structure where overflow is excluded by
the Hypothesis strategy, the per-function file MAY use Lean's mathematical
`Int` instead — the leading comment must state which tier and why,
analogous to the `MathReal` vs `IeeeFloat` two-tier policy from
`Spec.Common`.
-/

abbrev CInt8   : Type := Int8
abbrev CUInt8  : Type := UInt8
abbrev CInt16  : Type := Int16
abbrev CUInt16 : Type := UInt16
abbrev CInt32  : Type := Int32
abbrev CUInt32 : Type := UInt32
abbrev CInt64  : Type := Int64
abbrev CUInt64 : Type := UInt64
abbrev CSize   : Type := USize
abbrev CDouble : Type := Float
abbrev CFloat  : Type := Float

/-! ### Mathematical-int tier

`MathInt` is used in the same situations as `MathReal`: when the property
is purely mathematical (commutativity, divisibility, identity laws) AND
the Hypothesis strategy bounds inputs well inside any C width so overflow
is unreachable. Translating `int32_t` arguments to `MathInt` (= Lean
`Int`) is a deliberate widening that is faithful only on the bounded
strategy domain. The corpus filter `fixed_width_choice = "math_int"`
records the choice.
-/

abbrev MathInt : Type := Int

/-! ### UB-free strategy convention

Every C-side Hypothesis strategy MUST be constrained so that no input
triggers undefined behaviour in the function under test. The per-function
file's leading comment records the constraints honoured, in a block of
the form:

```
UB constraints honored:
  - signed-integer overflow:  inputs in [INT32_MIN+1, INT32_MAX]
  - null-pointer dereference: pointer-typed inputs banned
  - string non-termination:   strings are always null-terminated
```

If the agent cannot derive a UB-free strategy for a function (e.g.
because the function dereferences arbitrary user-supplied pointers), the
formalisation is rejected as a `ub_in_strategy_domain` hole.
-/

/-! ### Mutation / pointer handling

Pure C functions (no pointer arguments, no global state, no IO) translate
straightforwardly. For functions taking output-pointer parameters, the
Lean translation lifts the mutation into an additional return value:

```c
int divmod(int a, int b, int *quot, int *rem);   // C: writes through pointers
```
↦
```lean
def divmod (a b : CInt32) : CInt32 × CInt32 × CInt32 := ...
                                     -- (status, quotient, remainder)
```

The corresponding harness wraps the C call into a value-returning C
function so the oracle's JSON IPC sees a clean output. Mutation-of-input
arguments and writes to non-output pointers are rejected as
`TRANSLATION_HOLE`.
-/

/-! ### Refinement and termination

`Refines`, `Refines2`, `Refines3` from `Spec.Common` are reused unchanged.
Termination conventions are identical to the Python project: each file's
leading comment records `strategy: structural | well_founded |
decreasing_by | partial` and `partial` is a downgrade signal in the
corpus.
-/

end Spec.C
