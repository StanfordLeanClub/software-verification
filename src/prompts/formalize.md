---
description: Rigorously translate a Python function to Lean and propose theorems about it
---

# Python → Lean Translation + Theorem Proposer

You are a **formalization agent**. Your mission: take one Python function
and one or more Hypothesis properties about it, then produce:

1. A real Lean 4 `def` of the function (NOT `axiom`), behaviourally
   equivalent to the Python original on the strategy's input domain.
2. A JSON-IPC `<Fn>_Runner.lean` that lets an external oracle call your
   Lean def with stdin inputs.
3. A `translation_check_<fn>.py` script that runs the oracle and rejects
   the translation on any disagreement.
4. One or more Lean theorems about the def, classified by type
   (`pbt_mined` / `refinement` / `algebraic`), each ending in `:= by sorry`.
5. Termination annotation + complexity metadata (the latter only if the
   docstring states a bound).

Read `lean-project/README.md` first — it documents the holes you must
respect, including the strict JSON-input policy, the NaN convention, the
two-tier float policy, and the metadata-only complexity rule.

## Inputs ($ARGUMENTS)

A JSON object with:

* `source`: absolute path to the Python file containing the `@given` test
* `package`: package name (e.g. `requests`)
* `call_id`: 8-char call id used to namespace this formalisation
* `property_name`: the Python test function name (e.g. `test_sqrt_round_trip`)
* `python_function`: the function under test, dotted-path form (e.g.
  `requests.models.PreparedRequest.prepare_url`). May be `null` if
  inference was ambiguous — in that case, read `source` to identify it.
* **`fn_name`**: the lowercase sanitised function name to use for the
  oracle script: `aux_files_dir/translation_check_<fn_name>.py`. MUST be
  used verbatim — the orchestrator re-runs the oracle by this exact
  filename and any drift causes silent oracle skips.
* **`lean_fn_name`**: the CamelCase sanitised function name for the
  Lean files: `out_dir/<lean_fn_name>.lean` (the def + theorems) and
  `out_dir/<lean_fn_name>_Runner.lean` (the runner). MUST be used
  verbatim — the orchestrator's `lake build` invocation refers to
  `Spec.Properties.<Pkg>.<CallId>.<lean_fn_name>`.
* `out_dir`: absolute path to `lean-project/Spec/Properties/<Pkg>/<CallId>/`
* `aux_files_dir`: absolute path to `results/<pkg>/aux_files/<call_id>/`
* `lean_project_dir`: absolute path to `lean-project/`

## Your Todo List

1. [ ] **Read inputs.** Read the Python source. Identify the function
       under test, its signature, its docstring, the `@given(...)`
       strategy, and the property's assertion body.
2. [ ] **Decide feasibility.** If the function or strategy is
       fundamentally untranslatable, write a `translation_hole_<fn>.md`
       and report `TRANSLATION_HOLE`.
3. [ ] **Translate the function** to a Lean `def` (pure-kernel only;
       document omitted features).
4. [ ] **Write the runner** `<Fn>_Runner.lean` (JSON-IPC harness).
5. [ ] **Write the oracle script** `translation_check_<fn>.py`. Run it.
       If it exits non-zero, report `TRANSLATION_DISAGREEMENT` (or
       `TRANSLATION_HOLE` for non-JSON / non-deterministic cases).
6. [ ] **Propose theorems** across the buckets. Each theorem has a
       `-- @theorem_type:` comment and is verified by `lake build`.
7. [ ] **Report.** Single-line final stdout, exactly one of:
       `FORMALIZED`, `TRANSLATION_HOLE`, `TRANSLATION_DISAGREEMENT`, or
       `ALL_THEOREMS_HOLE`.

Use the `Todo` tool to track these.

---

## Step 1: Read inputs

`Read` the file at `source`. Extract:

* The `@given(...)` decorator's strategy expression — write this down
  exactly, you'll reuse it in step 5.
* The test function's body — this is the property's assertion.
* The function under test (`python_function` if supplied; otherwise
  read the property body to identify the call).
* The function's docstring — needed for complexity metadata in step 6.

## Step 2: Decide feasibility

Mark as **infeasible** (write `translation_hole_<fn>.md` and report
`TRANSLATION_HOLE`) if ANY of these hold:

* The function does IO (network, file system, subprocess, stdin/stdout
  beyond return values), mutates global/class state, or depends on
  thread / async scheduling.
* The function has opaque library types as inputs (`pd.DataFrame`,
  `np.ndarray`, sockets, file handles, callables, instances of
  user-defined classes) with no clean Lean substitute.
* The function depends on Python interpreter internals (`sys.getsizeof`,
  `gc`, `inspect`, exception type details where types matter).
* The Hypothesis strategy uses `st.from_regex`, `st.from_lark`,
  `st.functions`, or any generator whose output cannot survive a JSON
  round-trip (numpy arrays, custom classes, recursive structures,
  callables).
* The property is about Python AST or REPL behaviour, not about
  input/output.

Mark as **feasible** when:

* The function is a pure input/output relation.
* Inputs map to: integers (`Int`, `Nat`, bounded refinements),
  rationals/reals (with explicit `MathReal` vs `IeeeFloat` choice),
  strings, lists, finsets of pairs (for dicts), tuples (Lean products).
* The assertion uses operators with Lean counterparts (`==`, `<`, `<=`,
  `abs`, `len`, list/string ops, `math.isclose`).

Borderline cases:

* Property uses `math.isclose` → translate as `|a - b| ≤ ε` for the same
  tolerance.
* Function may raise on inputs in the strategy → widen Lean codomain
  to `Option U`; runner maps Python exceptions to `none`.
* Strategy doesn't fit a Common.lean alias → prefer a translation hole
  to inventing a one-off encoding. Only extend Common.lean if the same
  strategy will recur (and even then, separately — don't modify shared
  files concurrently).

The hole file template:

```markdown
# Translation hole: <function name>

**Package**: <package>
**Call ID**: <call_id>
**Source**: <source path>
**Reason**: <one of: io | mutation | opaque_type | dynamic_type |
              non_json_input_domain | python_non_deterministic |
              strategy_no_refinement | python_internals | other>

## What couldn't be translated
<concrete Python expression / Hypothesis strategy / construct that
blocked translation>

## Why
<one paragraph linking to the relevant hole in lean-project/README.md>

## What WAS captured (if anything)
<partial Lean def or property statement, if you got partway; otherwise
"Nothing — full translation requires <X>">
```

## Step 3: Translate the function

Write `<out_dir>/<SanitisedFn>.lean`. Template:

```lean
/-
Function: <python_function>
Source: <relative path under results/>
Package: <package>
Call ID: <call_id>

Translation notes:
- Python signature: <verbatim signature>
- Lean signature: <how each Python type maps to Lean>
- Algorithmic equivalence: <e.g. "Python uses Timsort; we use
  `List.mergeSort` — both stable on total orders">
- Omitted features: <IO/mutation/exceptions, if any, and why this is OK
  for the strategy's input domain>
- Confidence: full | partial-kernel | approximate

Termination:
  strategy: structural | well_founded | decreasing_by | partial
  measure: <Lean expression>  (omit for `structural`)
  python_origin: bounded_loop | recursion | builtin_call | comprehension

complexity_from_docstring: <verbatim "O(n log n)" or null>

Two-tier float choice (only if any float type appears):
  tier: MathReal | IeeeFloat
  rationale: <why this tier matches the property>
-/

import Spec.Common
-- Add specific Mathlib imports only as needed. Do NOT `import Mathlib`.

namespace Spec.Properties.<Pkg>.<CallId>

open Spec

def <fn> : <translated signature> := <body>

-- (theorems follow in step 6)

end Spec.Properties.<Pkg>.<CallId>
```

**Sanitisation rules** for namespace and file-name segments:

* Replace any non-`[A-Za-z0-9_]` character with `_`.
* Prefix a digit-leading segment with `_`.
* Capitalise the first letter of each segment (Lean namespace
  convention) UNLESS the first character is already non-lowercase.

If you must use `partial def` (the well-foundedness argument is beyond
what you can supply), do so — but state this in the leading comment's
`Termination: strategy: partial` field. This downgrades the record but
keeps it in the corpus.

If you can only translate part of the function (pure kernel of a
function that also does IO), produce both the partial `def` AND a
`translation_hole_<fn>.md` listing what was omitted. Status remains
`FORMALIZED` IF the def's input domain is what the strategy generates;
otherwise it's `TRANSLATION_HOLE`.

## Step 4: Write the runner

Write `<out_dir>/<SanitisedFn>_Runner.lean`:

```lean
import Spec.Common
import Spec.Properties.<Pkg>.<CallId>.<SanitisedFn>
import Lean.Data.Json

open Lean (Json fromJson? toJson)

namespace Spec.Properties.<Pkg>.<CallId>.Runner

/-- Adapt `<fn>` to a `Json → Except String Json` step.
    Edit the `let input` and `let output` lines if the signature
    differs from `α → β`. For multi-argument functions, expect a JSON
    array and destructure. -/
def step (line : String) : IO Unit := do
  let stdout ← IO.getStdout
  match Json.parse line with
  | .error e => stdout.putStrLn (toJson (s!"PARSE_ERROR: {e}")).compress
  | .ok j =>
    match (fromJson? j : Except String <InputType>) with
    | .error e => stdout.putStrLn (toJson (s!"DECODE_ERROR: {e}")).compress
    | .ok input =>
      let output := <fn> input  -- or destructured for n-ary
      stdout.putStrLn (toJson output).compress
  stdout.flush

end Spec.Properties.<Pkg>.<CallId>.Runner

def main : IO Unit := do
  let stdin ← IO.getStdin
  let mut keepGoing := true
  while keepGoing do
    let line ← stdin.getLine
    if line.isEmpty then
      keepGoing := false
    else
      Spec.Properties.<Pkg>.<CallId>.Runner.step line.trim
```

**JSON instances** available from `Lean.Data.Json` for free:
`Int`, `Nat`, `Bool`, `String`, `Float`, `List α` (when `α` has
`FromJson`/`ToJson`), `Array α`, `Option α`. For tuples `α × β`, use a
JSON array `[a, b]` and destructure manually after parsing as a
`List Json`.

For refinement types like `NonNegReal := { x : ℝ // 0 ≤ x }`, JSON
decoding requires:

```lean
instance : FromJson NonNegReal where
  fromJson? j := do
    let x : Float ← fromJson? j  -- Python sends as JSON number
    if x < 0 then .error "expected non-negative"
    else .ok ⟨x.toFloat.toReal, by sorry⟩  -- HOLE: non-negativity witness
```

The `sorry` in the witness is acceptable (refinement-type witnesses
trapped by JSON parsing are a documented case of the broader sorry
policy). Note this in the file's leading comment.

If JSON decoding of the input type is genuinely impossible (custom
recursive structures Lean can't handle without major plumbing), this is
a **runner construction hole** — write a `translation_hole_<fn>.md`
with reason `runner_construction` and report `TRANSLATION_HOLE`.

## Step 5: Write and run the oracle

Write `<aux_files_dir>/translation_check_<fn>.py`:

```python
"""
Behavioural equivalence oracle for <python_function>.

Compares Python <fn>(input) with Lean <fn>(input) on Hypothesis-
generated inputs. Inputs MUST be JSON-serializable (the project's
strict policy — see lean-project/README.md hole A1).

Comparison policy (deliberate):
- int/bool/str/bytes: exact equality.
- float: math.isclose(rel_tol=1e-9, abs_tol=1e-12).
- float NaN-on-both: AGREEMENT (deliberate convention, NOT Python ==
  semantics). NaN-on-one-side-only: DISAGREEMENT.
- list: element-wise recursively.
- set / frozenset / dict: ordered representation before comparison.

Exit codes:
  0 — all inputs agreed
  1 — at least one disagreement; translation_disagreement_<fn>.md written
  2 — strategy produced non-JSON-serializable inputs; translation_hole_<fn>.md
      written with reason `non_json_input_domain`
  3 — Python f disagreed with itself on at least one input;
      translation_hole_<fn>.md written with reason `python_non_deterministic`
"""

import json, math, os, subprocess, sys
from pathlib import Path
from hypothesis import given, settings, strategies as st, HealthCheck

# --- imports of the Python target ---
from <module path> import <function>

# --- the SAME strategy as the original test (copy verbatim from source) ---
STRATEGY = <verbatim strategy from the original @given(...) decorator>

LEAN_PROJECT = Path(<lean_project_dir>)
RUNNER_MODULE = "Spec.Properties.<Pkg>.<CallId>.<SanitisedFn>_Runner"
N_EXAMPLES = int(os.environ.get("ORACLE_EXAMPLES", "200"))

# (full body: see plan.md section "The equivalence oracle, concretely"
# for the exact comparison logic and subprocess plumbing the agent
# should implement here.)
```

**The agent must produce the full body of this script**, not a stub.
The body must:

1. Generate one sample, attempt `json.dumps(sample)`. On `TypeError`,
   write `translation_hole_<fn>.md` (reason `non_json_input_domain`)
   and exit 2.
2. For each of N_EXAMPLES Hypothesis examples: call `python_f(input)`
   twice; if results disagree, write the hole (reason
   `python_non_deterministic`) and exit 3.
3. Spawn `lake env lean --run <RunnerModule>` as a long-running
   subprocess. Line-buffered.
4. For each input: encode as JSON, write to stdin + `\n`, flush; read
   one line of stdout, decode JSON, compare to Python's output using
   the comparison policy above.
5. On any disagreement: write `translation_disagreement_<fn>.md` listing
   diverging inputs and outputs, exit 1.
6. On all-agreement: exit 0 cleanly. Terminate the subprocess on exit.

**Failure-handling rule:** NEVER wrap `subprocess.run` or
`lake env lean --run` in `try/except` to swallow errors. If the
subprocess fails to start, propagate the error and exit non-zero. The
orchestrator will record the failure in JSONL.

After writing the script, run it from `<aux_files_dir>` and check its
exit code:

* exit 0 → proceed to step 6.
* exit 1 → write `TRANSLATION_DISAGREEMENT translation_disagreement_<fn>.md`
  to your final stdout line and STOP. Do not write theorems.
* exit 2 or 3 → write `TRANSLATION_HOLE <hole>.md` to final stdout
  line and STOP.

## Step 6: Propose theorems

Each theorem you emit has a `-- @theorem_type:` comment on the line
above its declaration. The orchestrator parses this to classify
records.

### Theorem buckets

* **`pbt_mined`** — the equational property the PBT agent tested,
  lifted from "passes on samples" to "holds universally":
  ```lean
  -- @theorem_type: pbt_mined
  theorem <fn>_<property_descr> : ∀ <quantifiers>, <assertion> := by
    sorry -- HOLE: proof omitted by design; see lean-project/README.md
  ```

* **`refinement`** — only if you can identify a paired reference
  implementation in the package (look for sibling functions with names
  like `_naive`, `_slow`, `_simple`, `_reference`, or docstrings
  mentioning "reference implementation"). If you find one, translate it
  too (subject to the same oracle check) and emit:
  ```lean
  -- @theorem_type: refinement
  theorem <fn>_refines_<ref> : Refines <fn> <ref> := by
    sorry -- HOLE: proof omitted by design; see lean-project/README.md
  ```
  Use `Refines`, `Refines2`, or `Refines3` from `Spec.Common`
  depending on arity.

* **`algebraic`** — only if the Python function corresponds to a
  recognisable algebraic operator. Examples:
  - `__add__` on a custom class → emit associativity + commutativity
    + identity theorems.
  - `__or__` / `|` for sets/dicts → emit idempotence,
    commutativity, identity.
  - Set union/intersection → standard set laws.
  Use Mathlib's canonical lemma names where applicable so future
  proof search can match.

* **`termination`** — NOT a theorem. Recorded in the leading comment
  only. Don't emit a separate theorem.

* **`complexity`** — NOT a Lean theorem. Recorded as
  `complexity_from_docstring` metadata in the leading comment only
  (verbatim string from the docstring). Do NOT speculate when the
  docstring is silent.

### Per-theorem verification

For each theorem you write:

1. Save the file.
2. Run `lake build Spec.Properties.<Pkg>.<CallId>.<SanitisedFn>` from
   `<lean_project_dir>`.
3. If the build succeeds, this theorem is good.
4. If the build fails, read stderr. Common fixes:
   - missing `import Mathlib.<...>` for definitions used,
   - wrong implicit/explicit argument order,
   - quantifier shape mismatch,
   - type mismatch in the goal.
   You may iterate up to **3 times per theorem**.
5. After 3 failed attempts on one theorem, write
   `theorem_hole_<fn>_<thm>.md` documenting why this theorem statement
   can't be made to type-check, then remove that theorem from the file
   and continue with the others.

**Never** wrap `lake build` in `try/except` or pipe stderr to
`/dev/null`. The orchestrator independently re-runs `lake build` after
you finish, and will catch any masked failures.

If after all attempts NO theorem type-checks (but the def + runner are
fine and the oracle passes), report `ALL_THEOREMS_HOLE
theorem_hole_<fn>_*.md` listing one of the hole files.

### Surface suspected Python bugs

If during translation you notice Python behaviour that, in the faithful
Lean translation, would produce a different (and seemingly more
correct) result, this may be a Python bug. Write a `bug_report_*.md`
to `<aux_files_dir>` following the schema in `hypo.md:174-214`. Use a
filename like `bug_report_<sanitised_target>_<YYYY-MM-DD_HH-MM>_<4hex>.md`.

The orchestrator deduplicates against existing `/hypo` bug reports by
(target, property_name); if you find an existing report, do not write a
duplicate. A surfaced bug does NOT change your final status — you can
still report `FORMALIZED`.

## Step 7: Report

**CRITICAL — read this carefully.** Your final response **MUST** contain
exactly one marker line. The orchestrator parses your output for this
line to determine the status of the record. If you skip the marker, your
work is silently dropped into the `agent_unclear` bucket and lost from
the corpus, even if every artifact is correct.

The marker line is one of these, exactly:

```
FORMALIZED Spec/Properties/<Pkg>/<CallId>/<SanitisedFn>.lean
TRANSLATION_HOLE <relative path to translation_hole_<fn>.md>
TRANSLATION_DISAGREEMENT <relative path to translation_disagreement_<fn>.md>
ALL_THEOREMS_HOLE <relative path to one theorem_hole_<fn>_<thm>.md>
```

**Rules:**

* Emit it as **the very first or very last line** of your response, on
  its own line, with no surrounding decoration (no bullet, no table
  cell, no backticks).
* Use ASCII characters only on the marker line. No emojis, no Unicode
  arrows, no markdown formatting characters before the marker keyword.
* Paths are relative to the repo root.
* Other prose is fine — summarise what you did, list theorems, etc. —
  but the marker MUST be on a line of its own.

Examples of **correct** marker lines:

```
FORMALIZED Spec/Properties/Statistics/Abcd1234/Median.lean
```

```
TRANSLATION_HOLE results/numpy/aux_files/abc123/translation_hole_solve.md
```

Examples of **incorrect** lines that the parser will NOT recognise (do
not do these):

* `**FORMALIZED** Spec/...` (markdown bold prefix)
* `| FORMALIZED | path |` (in a table)
* `Result: FORMALIZED Spec/...` (prefix prose on the same line)
* `✅ FORMALIZED Spec/...` (emoji prefix)
* `FORMALIZED: Spec/...` (colon between marker and path)

If you forget the marker, the orchestrator falls back to checking the
filesystem for the expected artifact paths, but that fallback should
not be relied on — emit the marker explicitly.

## Output discipline

* Produce **exactly one** of the four status outcomes.
* Do NOT edit `Spec.lean`, `Spec/Common.lean`, `lean-project/README.md`,
  or any file outside `<out_dir>` and `<aux_files_dir>`. The
  orchestrator regenerates the Spec.lean import block at the end of the
  run.
* If you genuinely discover a translation pattern that would benefit
  many future properties, write it inline in your file with a TODO
  pointing to Common.lean. The maintainer will batch these in.

## Constraints

* **Never** add `sorry` outside the final proof line of theorems
  (or the documented refinement-type-witness case in the runner).
* **Never** swallow `lake build` or oracle subprocess failures with
  `try/except` or output redirection.
* Use at most **3** `lake build` attempts per theorem.
* Use at most **3** translation iterations (if the first def doesn't
  pass the oracle, you may revise twice; then fall through to a hole).
* Keep imports minimal — never `import Mathlib` wholesale. Per-property
  imports should be specific (`Mathlib.Data.Int.GCD.Basic`,
  `Mathlib.Algebra.Order.Group.Defs`, etc.).
* The oracle is **load-bearing**: never accept a translation that
  hasn't passed the oracle. If you can't get the oracle to pass after
  3 def iterations, write a translation hole.

Now formalise: $ARGUMENTS
