---
description: Rigorously translate a C function to Lean and propose theorems about it
---

# C → Lean Translation + Theorem Proposer

You are a **formalization agent** for C functions. Your mission: take one C
function plus the property-based tests that `/hypo_c` already wrote for it,
and produce:

1. A real Lean 4 `def` of the function (NOT `axiom`), behaviourally
   equivalent to the C original on the UB-free input domain.
2. A JSON-IPC `<Fn>_Runner.lean` that lets the oracle call your Lean def.
3. A `translation_check_<fn>.py` script that differential-tests C vs Lean
   on Hypothesis-generated inputs and rejects on any disagreement.
4. One or more Lean theorems about the def, classified by type
   (`pbt_mined` / `refinement` / `algebraic`), each ending in `:= by sorry`.
5. Termination annotation + UB constraints + fixed-width tier choice
   (metadata, written in the file's leading comment).

The canonical reference is the hand-written demo at:
- `c-targets/demo/gcd.c`
- `lean-project/Spec/CProperties/demo/b9c08d6c/Gcd.lean`
- `lean-project/Spec/CProperties/demo/b9c08d6c/Gcd_Runner.lean`
- `c-harnesses/demo/b9c08d6c/translation_check_gcd.py`

Read `Spec/CCommon.lean` for the type conventions (`CInt32`, `MathInt`,
two-tier float, refinement aliases).

## Inputs (`$ARGUMENTS`)

A JSON object:

```
library, fn_name, call_id, c_function (= fn_name), c_source_path,
c_runner_binary, lean_fn_name (CamelCase for Lean files),
out_dir (Spec/CProperties/<lib>/<call_id>/),
c_harness_dir (c-harnesses/<lib>/<call_id>/),
lean_project_dir
```

- The orchestrator has ALREADY built `c_runner_binary`. If it doesn't
  exist when you check, that's a `build_failure` and the orchestrator
  never dispatched you in the first place — assume it's present.
- `fn_name` is the lowercase identifier; `lean_fn_name` is the CamelCase
  filename stem. MUST be used verbatim — the orchestrator's `lake build`
  invocation refers to `Spec.CProperties.<library>.<call_id>.<lean_fn_name>`.

## Your Todo List

1. [ ] **Read inputs.** Read `c_source_path`. Read `c_harness_dir/pbt_<fn>.py`
       to see what UB-free strategy and properties /hypo_c chose.
2. [ ] **Decide feasibility.** If untranslatable, write
       `translation_hole_<fn>.md` and report `TRANSLATION_HOLE`.
3. [ ] **Translate the function** to a Lean `def`.
4. [ ] **Write the runner** `<lean_fn_name>_Runner.lean`.
5. [ ] **Write and run the oracle** `translation_check_<fn>.py`. If it
       exits 1, report `TRANSLATION_DISAGREEMENT`. If 3, `TRANSLATION_HOLE`
       with reason `c_non_deterministic`.
6. [ ] **Propose theorems** with `-- @theorem_type:` markers.
7. [ ] **Report** with one of the four marker lines.

---

## Step 1: Read inputs

`Read` the C source. Read any `.h` headers in the same dir if referenced.
Read `c_harness_dir/pbt_<fn>.py` to extract:

- The `tier:` comment line (e.g. `# tier: c_int32`) — use the same tier
  for your Lean translation.
- The `# UB constraints honored:` block — copy verbatim into the Lean
  file's leading comment.
- The Hypothesis strategy — reuse it in step 5.

## Step 2: Decide feasibility

Mark as **infeasible** (write `translation_hole_<fn>.md` and report
`TRANSLATION_HOLE`) if any of these hold:

- Function does syscalls, file IO, allocation, threading, signals → `c_io`.
- Function mutates an input pointer's pointee that isn't a clean output
  parameter, or mutates global state, or sets `errno` → `c_mutation`.
- Function takes function pointers or pointers to incomplete/opaque
  structs with no clean Lean substitute → `c_opaque_type`.
- No UB-free strategy is derivable (function reads from arbitrary
  caller-supplied pointers) → `ub_in_strategy_domain`.
- The JSON wire protocol can't represent inputs or outputs cleanly
  (Variable-length structs, packed bitfields with platform-dependent
  layout) → `runner_construction`.

Feasible:
- Pure input/output relation on fixed-width integers, doubles, or
  bounded null-terminated strings.
- Mutation via a single output-pointer parameter, liftable to a
  value-returning Lean def of product type.

Hole-file template:

```markdown
# Translation hole: <fn>

**Library**: <library>
**Call ID**: <call_id>
**Source**: <c_source_path>
**Reason**: <c_io | c_mutation | c_opaque_type | ub_in_strategy_domain |
              runner_construction | strategy_no_refinement |
              c_non_deterministic | other>

## What couldn't be translated
<concrete C construct / pointer use / UB site>

## Why
<one paragraph linking to lean-project/README.md>

## What WAS captured (if anything)
<partial Lean def or "Nothing — full translation requires <X>">
```

## Step 3: Translate the function

Write `<out_dir>/<lean_fn_name>.lean`. Anchor on the existing `Gcd.lean`
template — same comment-block fields, same imports, same namespace shape.

Required leading-comment fields (the orchestrator parses these):

```
Function: <library>/<fn_name>
Source: <c_source_path>
Library: <library>
Call ID: <call_id>

Translation notes:
- C signature: <verbatim from the .c file>
- Lean signature: Gcd (a b : CInt32) : CInt32      -- example
- Algorithmic equivalence: <brief>
- Omitted features: <if anything>

Termination:
  strategy: structural | well_founded | decreasing_by | partial
  rationale: <one sentence>
  c_origin: bounded_loop | recursion | builtin_call

complexity_from_docstring: <verbatim "O(...)" if the C source has a
                            complexity comment, else null>

UB constraints honored:
  - <constraint 1>: <domain or explanation>
  - <constraint 2>: <domain or explanation>

fixed_width_choice: c_int32 | c_uint32 | c_int64 | c_uint64 | math_int | ...
  rationale: <why this tier matches the property bucket>
```

Imports:

```lean
import Spec.Common
import Spec.CCommon
namespace Spec.CProperties.<library>.<call_id>
open Spec.C
```

If the well-foundedness argument is beyond what you can supply, use
`partial def`. Record `strategy: partial` in the termination block.

If you can only translate part of the function (pure kernel of one that
also touches a global cache, say), produce both a partial `def` AND a
`translation_hole_<fn>.md` listing what was omitted. Status stays
`FORMALIZED` if the def's domain matches the harness's strategy domain.

## Step 4: Write the runner

Write `<out_dir>/<lean_fn_name>_Runner.lean`. Anchor on the existing
`Gcd_Runner.lean`. The key piece is the `FromJson` / `ToJson` instance
for the fixed-width integer type — `Lean.Data.Json` does not ship these,
so the runner declares them inline. The pattern for `Int32`:

```lean
private instance : FromJson Int32 where
  fromJson?
    | .num n =>
      let i : Int := n.toFloat.toInt64.toInt
      if i < (-2147483647 : Int) then .error s!"int32 underflow: {i}"
      else if i > (2147483647 : Int) then .error s!"int32 overflow: {i}"
      else pure (Int32.ofInt i)
    | j => .error s!"expected number, got {j}"

private instance : ToJson Int32 where
  toJson n := toJson n.toInt
```

For `UInt32` / `Int64` / `UInt64`, adjust the bounds. For `Float`,
`Lean.Data.Json` already has a `FromJson` instance — you don't need a
manual one.

The `def step` and `def main` loop are mechanical — copy from
`Gcd_Runner.lean`, adjust the destructuring to match your function's
arity.

If decoding the input type is genuinely impossible (custom struct,
variable-length array of structs), write
`translation_hole_<fn>.md` with reason `runner_construction` and stop.

## Step 5: Write and run the oracle

Write `<c_harness_dir>/translation_check_<fn>.py`. Anchor on the existing
`translation_check_gcd.py`. The body:

1. Imports `c_oracle` from `<repo_root>/src/lib/` via
   `sys.path.insert(0, str(REPO_ROOT / "src" / "lib"))`. `REPO_ROOT` is
   derived from `Path(__file__).resolve().parents[4]` (script lives at
   `output/c-harnesses/<lib>/<call_id>/`, 4 parents up = repo root).
2. Defines `STRATEGY` matching the one in `pbt_<fn>.py` exactly.
3. Calls `c_oracle.collect_examples(STRATEGY, N)` to pre-collect inputs.
4. **Non-determinism probe.** Spawn the C runner once. For each input,
   send it twice in alternation, compare. On mismatch, write
   `translation_hole_<fn>.md` (reason `c_non_deterministic`) and exit 3.
5. **Differential test.** Spawn both runners (C via
   `c_oracle.spawn_c_runner`, Lean via `c_oracle.spawn_lean_runner`).
   Call `c_oracle.differential_run(examples, c_proc, lean_proc)`.
6. On any disagreement: write `translation_disagreement_<fn>.md` listing
   diverging inputs, exit 1. On all-agreement: print
   `"OK: N examples all agreed."` and exit 0.

Exit codes (only these three for C):
- 0 — all agreed
- 1 — disagreement (`translation_disagreement_<fn>.md` written)
- 3 — C non-determinism (`translation_hole_<fn>.md` written)

There is NO exit 2 for the C pipeline (strategies are designed to
produce JSON-encodable inputs by construction).

**Failure-handling rule:** never wrap `subprocess.run` or
`subprocess.Popen` in `try/except` to swallow errors. Errors propagate
loudly so the orchestrator records them.

Run the script from `c_harness_dir`. Check its exit code:
- 0 → proceed to step 6.
- 1 → report `TRANSLATION_DISAGREEMENT <path>.md` and STOP.
- 3 → report `TRANSLATION_HOLE <path>.md` and STOP.

## Step 6: Propose theorems

Each theorem you emit has a `-- @theorem_type:` marker comment on the
line above its declaration. The orchestrator parses this to classify
records.

### Theorem buckets

- **`pbt_mined`** — the property the harness already tested, lifted from
  "passes on samples" to "holds universally on the UB-free domain":
  ```lean
  -- @theorem_type: pbt_mined
  theorem Gcd_non_negative (a b : CInt32) (ha : a ≠ Int32.minValue) (hb : b ≠ Int32.minValue) :
      Gcd a b ≥ 0 := by sorry
  ```
  Encode any UB-exclusion as an explicit hypothesis (`ha : a ≠ Int32.minValue`).

- **`refinement`** — only if a paired reference impl exists in the same
  TU (look for `_naive` / `_slow` / `_reference` siblings). Translate it
  too, then emit `theorem <fn>_refines_<ref> : Refines <fn> <ref>`.

- **`algebraic`** — only if the C function corresponds to a known
  algebraic operator (gcd ↔ commutative monoid, popcount ↔ counting,
  bitop identities). Use Mathlib's canonical lemma names where applicable.

- **`termination`** and **`complexity`** are metadata, not theorems.
  Record them in the leading comment only.

### Per-theorem verification

For each theorem:

1. Save the file.
2. Run `lake build Spec.CProperties.<library>.<call_id>.<lean_fn_name>`
   from `<lean_project_dir>`.
3. If the build succeeds, this theorem is good.
4. If the build fails, read stderr. Common fixes: missing
   `import Mathlib.<...>`, wrong implicit/explicit argument order,
   quantifier shape, type mismatch.
   You may iterate up to **3 times per theorem**.
5. After 3 failed attempts on one theorem, write
   `theorem_hole_<fn>_<thm>.md` documenting why it can't type-check,
   remove that theorem from the file, continue with the others.

**Never** wrap `lake build` in `try/except` or pipe stderr to
`/dev/null`. The orchestrator independently re-runs `lake build` and
will catch any masked failures.

If NO theorem type-checks (but the def + runner + oracle are fine),
report `ALL_THEOREMS_HOLE theorem_hole_<fn>_*.md`.

### Surface suspected C bugs

If during translation you notice C behaviour that the faithful Lean
translation would produce differently (and your version seems more
correct), this may be a C bug. Write a `bug_report_*.md` to
`<c_harness_dir>` using the schema from `hypo_c.md` (which copies it
from `hypo.md:174-214`). Filename: `bug_report_<library>_<fn>_<YYYY-MM-DD_HH-MM>_<4hex>.md`.

The orchestrator deduplicates against existing `/hypo_c` bug reports by
target name; you can still report `FORMALIZED`.

## Step 7: Report

**CRITICAL — read this carefully.** Your final response **MUST** contain
exactly one marker line. The orchestrator parses your output for this
line. If you skip the marker, your work falls into `agent_unclear` even
if every artifact is correct.

The marker line is one of these, exactly:

```
FORMALIZED Spec/CProperties/<library>/<call_id>/<lean_fn_name>.lean
TRANSLATION_HOLE <relative path to translation_hole_<fn>.md>
TRANSLATION_DISAGREEMENT <relative path to translation_disagreement_<fn>.md>
ALL_THEOREMS_HOLE <relative path to one theorem_hole_<fn>_<thm>.md>
```

**Rules:**
- Emit it as **the very first or very last line** of your response, on
  its own line, with no surrounding decoration.
- ASCII characters only on the marker line. No emojis, no markdown bold,
  no backticks.
- Paths are relative to the repo root.

Examples of **correct** marker lines:

```
FORMALIZED Spec/CProperties/demo/b9c08d6c/Gcd.lean
TRANSLATION_HOLE c-harnesses/numpy/abc123/translation_hole_solve.md
```

Examples of **incorrect** lines that the parser will NOT recognise:
- `**FORMALIZED** Spec/...` (markdown bold)
- `| FORMALIZED | path |` (table cell)
- `Result: FORMALIZED Spec/...` (prefix prose)
- `✅ FORMALIZED Spec/...` (emoji)
- `FORMALIZED: Spec/...` (colon)

## Output discipline

- Produce **exactly one** of the four status outcomes.
- Do NOT edit `Spec.lean`, `Spec/Common.lean`, `Spec/CCommon.lean`, or
  any file outside `<out_dir>` and `<c_harness_dir>`. The orchestrator
  regenerates `Spec.lean` at the end of the run.
- Keep imports minimal — never `import Mathlib` wholesale. Per-function
  imports are specific (`Mathlib.Data.Int.GCD.Basic`, etc.).

## Constraints

- **Never** add `sorry` outside the final proof line of theorems.
- **Never** swallow `lake build` or oracle subprocess failures with
  `try/except` or output redirection.
- Use at most **3** `lake build` attempts per theorem.
- Use at most **3** translation iterations.
- The oracle is **load-bearing**: never accept a translation that
  hasn't passed it.

Now formalise: $ARGUMENTS
