/-
Shared definitions and translation conventions for the Python→Lean corpus.

This module fixes the conventions used by every per-property file under
`Spec/Properties/`. Per-property files written by `/formalize` import this
module and reuse the aliases below.

Read `lean-project/README.md` first — it documents the holes (Python↔Lean
semantic gap, oracle policy, `sorry` policy, float semantics, dynamic-type
handling) that shape everything in this directory.
-/

import Mathlib.Data.Real.Basic
import Mathlib.Data.List.Basic
import Mathlib.Data.Finset.Basic
import Mathlib.Algebra.Group.Defs
import Mathlib.Algebra.Order.Group.Defs
import Mathlib.Order.Basic

namespace Spec

/-! ### Refinement aliases for common Hypothesis strategies

The translation convention is:

* `st.integers()`                                ↦ `Int`
* `st.integers(min_value=a)`                     ↦ `{ n : Int // a ≤ n }`
* `st.integers(min_value=0)`                     ↦ `Nat` (preferred when 0 ≤ n is total)
* `st.floats(allow_nan=False, allow_infinity=False, …)`
                                                  ↦ `MathReal` (= ℝ) — see HOLE 3
* `st.floats(min_value=0, allow_nan=False, allow_infinity=False)`
                                                  ↦ `NonNegReal`
* `st.floats(min_value=a, max_value=b, allow_nan=False)`
                                                  ↦ `BoundedReal a b`
* `st.text()`                                    ↦ `String`
* `st.text(min_size=1)`                          ↦ `NonEmptyString`
* `st.lists(s)`                                  ↦ `List <translate(s)>`
* `st.lists(s, min_size=1)`                      ↦ `NonEmptyList <translate(s)>`
* `st.dictionaries(k, v)`                        ↦ `Finset (<translate(k)> × <translate(v)>)`
  (Python dicts have unique keys; insertion order is lost in this translation
  — properties depending on iteration order should fall through to a hole.)

If a Hypothesis strategy does not match any of the above, the agent writes
a `translation_hole_<fn>.md` rather than inventing a custom encoding.
-/

/-! #### Two-tier float policy

Python floats are IEEE-754 binary64. Lean has two relevant types:

* `Float` — Lean's IEEE-754 binary64 wrapper. Use when the *property* is
  about IEEE-754 runtime behaviour (rounding, signed zero, subnormals).
* `ℝ` — the mathematical reals (alias `MathReal` below). Use when the
  *property* is purely mathematical (associativity, monotonicity,
  triangle inequality, …) AND the Hypothesis strategy filters NaN/inf.

Per-property files MUST state in their leading comment which tier is
used and why. Files that conflate the two are translation holes.
-/

/-- Mathematical real — use for properties about ideal-real-number
behaviour, where IEEE-754 quirks are filtered out by the strategy. -/
abbrev MathReal : Type := ℝ

/-- IEEE-754 binary64 — use for properties about runtime float
arithmetic (rounding, signed zero, subnormals, NaN propagation). -/
abbrev IeeeFloat : Type := Float

/-- Bounded real with explicit lower and upper bounds. -/
abbrev BoundedReal (lo hi : ℝ) : Type := { x : ℝ // lo ≤ x ∧ x ≤ hi }

/-- Non-negative real. -/
abbrev NonNegReal : Type := { x : ℝ // 0 ≤ x }

/-- Non-empty string. -/
abbrev NonEmptyString : Type := { s : String // s ≠ "" }

/-- Non-empty list. -/
abbrev NonEmptyList (α : Type _) : Type _ := { xs : List α // xs ≠ [] }

/-! ### Refinement between paired implementations

When a Python codebase ships both a fast and a reference implementation
of the same function (common in numerical / parsing / ML libraries), the
`refinement` theorem bucket asserts they agree on every input.

The convention is to declare two Lean `def`s (one per implementation,
each independently equivalence-checked against its Python counterpart)
and then write `theorem fast_refines_ref : Refines fast ref`.

For n-argument functions, curry: `Refines (f a) (g a)` for fixed `a`,
or use `Refines2`, `Refines3` below.
-/

/-- `Refines fast ref` means: for every input, the two functions agree. -/
def Refines {α β : Type _} (fast ref : α → β) : Prop := ∀ x, fast x = ref x

/-- Two-argument refinement. -/
def Refines2 {α β γ : Type _} (fast ref : α → β → γ) : Prop :=
  ∀ x y, fast x y = ref x y

/-- Three-argument refinement. -/
def Refines3 {α β γ δ : Type _} (fast ref : α → β → γ → δ) : Prop :=
  ∀ x y z, fast x y z = ref x y z

/-! ### Termination annotation convention

Every per-property file's leading comment includes a block of the form:

```
Termination:
  strategy: structural | well_founded | decreasing_by | partial
  measure:  <expression>  (omit for `structural`)
  python_origin: bounded_loop | recursion | builtin_call | comprehension
```

This is metadata, not a Lean construct — Lean's totality discipline
already guarantees that any `def` (non-`partial`) terminates. We capture
*how* termination was discharged so the corpus is filterable by
termination strategy.

`partial def` is an escape hatch when total-recursion-discharge is too
hard for the agent. Files using `partial def` are tagged
`termination_annotation = "partial"` in the JSONL and downgraded for
downstream training.
-/

/-! ### Modelling Python functions

For functions that translate cleanly, the convention is **`def`, not
`axiom`** — the Lean side is a real implementation, behaviourally checked
against Python via the equivalence oracle. The Lean def + Python def
together form one corpus entry.

When Python features can't be translated (IO, mutation, opaque library
types, dynamic typing of `Any`, callables-as-data), the agent writes
either a partial Lean def covering only the pure kernel (and a
`translation_hole_<fn>.md` documenting what was omitted) OR rejects
formalisation entirely (`TRANSLATION_HOLE`).

For Python functions that may raise on inputs the Hypothesis strategy
admits, the Lean side widens the codomain to `Option <translated R>`
and the runner maps Python exceptions to `none`. Per-property files
document this convention in their leading comment.
-/

end Spec
