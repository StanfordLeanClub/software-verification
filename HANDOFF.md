# Handoff

You are an agent picking up this project on a fresh Linux server. This
file distills everything needed to continue the work. Read it end-to-end
before touching anything; then use `README.md` for the formal layout
diagram, `plan.md` for the implementation plan, and `lean-project/README.md`
for translation conventions.

---

## What this project is

A two-stage pipeline that uses Claude Code agents to produce a **theorem
corpus for downstream training of automated provers**. There are two
parallel pipelines:

| | Stage 1 (discover) | Stage 2 (formalize) |
|---|---|---|
| **Python pipeline** (mature, ~2284 properties generated historically) | `/hypo` agent reads a Python module, writes Hypothesis property tests, finds bugs | `/formalize` agent translates the Python function to a Lean 4 `def`, writes a JSON-IPC runner, runs a behavioral equivalence oracle (200 inputs), classifies 1–3 theorems into `pbt_mined`/`refinement`/`algebraic` buckets |
| **C pipeline** (new, scaffolding complete + 1 demo function) | `/hypo_c` agent reads a C function, derives a UB-free Hypothesis strategy, writes a JSON-IPC runner + build script + property tests | `/formalize_c` agent translates C to Lean `def`, writes Lean runner, runs C↔Lean differential oracle, emits classified theorems |

Every theorem ends in `:= by sorry`. **Proving them is a separate future
project** — this one's deliverable is the corpus.

The ultimate goal: **verified software**. This project is the
autoformalization half; a sibling project will train provers on what this
produces.

---

## Where we are right now

- **Python pipeline:** mature. 2284 property test files in
  `paper/results/`, 984 bug reports historically. End-to-end validated.
- **C pipeline:** scaffolding done, end-to-end validated on **one
  function** (`demo/gcd`) with hand-written artifacts. Agents
  (`/hypo_c`, `/formalize_c`) and orchestrators (`src/orchestrators/{run_c,formalize_c}.py`)
  exist but have **not been live-tested with real Claude dispatch yet**.
- **Project just moved from Windows to Linux:** all WSL/Windows
  machinery has been stripped. Subprocess calls assume Linux gcc + Linux
  bash directly.
- **Repository structure:** recently reorganized into
  `src/`, `inputs/`, `output/` (see README.md for the layout map).

The next meaningful action is **live-dispatching `/formalize_c` against
the existing `demo/gcd` artifacts** to confirm the agent prompt actually
reproduces a clean record. See "First commands to run" below.

---

## Linux server setup (one-time)

You need:

1. **Python ≥ 3.13** with `uv` (the user's preferred venv/pip wrapper).
2. **gcc** (any reasonable version; Ubuntu 22+ default is fine).
3. **Lean 4 toolchain via elan** (one-time, ~few minutes — fetches Mathlib oleans).
4. **Claude Code CLI** with a working subscription or API key.

```bash
# 1. Clone + venv
git clone <repo-url> agentic-pbt && cd agentic-pbt
uv venv .venv
uv pip install --python .venv/bin/python tqdm pytest hypothesis anthropic

# 2. Lean + Mathlib (one-time; takes a few minutes)
python src/tools/setup_lean.py

# 3. Sanity: rebuild + run the demo regression
bash output/c-harnesses/demo/b9c08d6c/build.sh
python output/c-harnesses/demo/b9c08d6c/translation_check_gcd.py
# Expect: "OK: 200 examples all agreed."

cd lean-project && lake build Spec.CProperties.demo.b9c08d6c.Gcd && cd ..
# Expect: build succeeds with 3 sorry warnings.

# 4. Unit tests
python -m pytest tests/ -q
# Expect: 156 pass (some tests need Lean; if no toolchain skip with -k 'not lean')
```

If steps 3–4 all pass, the codebase is healthy.

---

## Repository layout (skim)

```
src/
├── orchestrators/   run.py run_c.py formalize.py formalize_c.py
├── lib/             triviality_filter.py  c_oracle.py
├── tools/           export_corpus.py formalize_review.py scoring.py
│                    setup_lean.py dedupe_bug_reports.py run_check_issues.py
└── prompts/         hypo.md formalize.md hypo_c.md formalize_c.md
                     check-issue-exists.md
inputs/
├── c-targets/       C source under test + manifest.json
└── example_packages/  Python pipeline package manifests
output/                   pipeline outputs (mostly gitignored)
├── c-harnesses/<lib>/<call_id>/  Stage-1 C artifacts + Stage-2 oracle
├── results/<pkg>/                Python pipeline bug reports + logs
├── envs/                         virtualenvs (gitignored)
└── worker_*/, worker_c_*/        per-worker scratch (gitignored)
lean-project/             Lean 4 Lake workspace
tests/                    pytest suite + conftest.py
hypo-plugin/, paper/      packaging + frozen published artifacts
plan.md  README.md  HANDOFF.md  .gitignore
```

Top-level has **6 directories + 3 docs + .gitignore**. Every directory
has a single-word semantic role.

---

## First commands to run

In ascending order of cost / coverage. Stop at the first failure and
diagnose before continuing.

```bash
# A. Sanity-only (no money, no agents): regression on hand-written demo
bash output/c-harnesses/demo/b9c08d6c/build.sh
python output/c-harnesses/demo/b9c08d6c/translation_check_gcd.py    # ~30s
(cd lean-project && lake build Spec.CProperties.demo.b9c08d6c.Gcd)  # ~6s
python -m pytest tests/ -q                                          # ~30s

# B. Cheapest live agent test (~$0.25, ~90s): dispatch /formalize_c
#    against the existing demo/gcd Stage-1 artifacts.
#    NOTE: the existing JSONL record will dedup; remove it first.
> lean-project/c_formalization_results.jsonl
python src/orchestrators/formalize_c.py inputs/c-targets/manifest.json \
    --library demo --fn gcd --max-workers 1 --model opus

# C. Full Stage-1 + Stage-2 on demo/gcd (~$0.40, ~3 min).
#    WARNING: overwrites the hand-written baseline.
git stash push -- output/c-harnesses/demo/b9c08d6c lean-project/Spec/CProperties/demo/b9c08d6c
python src/orchestrators/run_c.py inputs/c-targets/manifest.json \
    --library demo --fn gcd --max-workers 1 --model opus
python src/orchestrators/formalize_c.py inputs/c-targets/manifest.json \
    --library demo --fn gcd --max-workers 1 --model opus
git diff   # compare agent output to baseline
```

For the **full Policy A sweep** (~$3.60, ~22 min) you must first hand-write
the missing C sources for the manifest entries — see "Open work" below.

---

## Pipeline architecture (one paragraph each)

### Python Stage 1 — `src/orchestrators/run.py` + `src/prompts/hypo.md`

For each `(package, module)` pair: dispatch `/hypo` in a worker dir.
Agent reads the Python module, generates Hypothesis property tests in
`test_*.py`, runs them, optionally writes `bug_report_*.md`. Orchestrator
collects artifacts into `output/results/<pkg>/{bug_reports,aux_files,logs}/`,
appends a row to `output/results/<pkg>/call_mappings.jsonl`. Dedup by
`module` string (latest-timestamp success in JSONL).

### Python Stage 2 — `src/orchestrators/formalize.py` + `src/prompts/formalize.md`

For each property file from Stage 1: dispatch `/formalize`. Agent
translates the Python function to `lean-project/Spec/Properties/<Pkg>/<CallId>/<Fn>.lean`
with classified theorems. Orchestrator **independently** re-runs
`lake build`, the triviality filter (rejects theorems discharged by
`decide`/`rfl`/`simp`/`omega`/`trivial`), and the oracle script. One
JSONL row per property in `lean-project/formalization_results.jsonl`.

### C Stage 1 — `src/orchestrators/run_c.py` + `src/prompts/hypo_c.md`

Manifest-driven (`inputs/c-targets/manifest.json`). For each
`(library, fn_name)`: derive deterministic
`call_id = sha256(f"{lib}:{fn}:v1").hexdigest()[:8]`, dispatch
`/hypo_c`. Agent derives a UB-free strategy from the C source, writes 4
artifacts to `output/c-harnesses/<lib>/<call_id>/`:
`<fn>_runner_main.c` (JSON-IPC), `build.sh`, `pbt_<fn>.py`,
`harness_<fn>.cc` (fuzztest template, not run). Build and pytest get
invoked. Bug reports collected into
`output/results/c/<lib>/bug_reports/`.

### C Stage 2 — `src/orchestrators/formalize_c.py` + `src/prompts/formalize_c.md`

Pre-builds the C runner via `bash build.sh` (records `status=build_failure`
if it fails — saves a Claude call). Dispatches `/formalize_c`. Agent
writes `lean-project/Spec/CProperties/<lib>/<call_id>/{Fn.lean, Fn_Runner.lean}`
plus a differential oracle at
`output/c-harnesses/<lib>/<call_id>/translation_check_<fn>.py`. Same
independent verification cycle as Python Stage 2. One row per function
in `lean-project/c_formalization_results.jsonl`.

---

## Key contracts to preserve

### Marker contract (all 4 agents)

The agent's final stdout line MUST be exactly one of:

```
FORMALIZED <relative-path-to-lean-file>
TRANSLATION_HOLE <relative-path-to-hole.md>
TRANSLATION_DISAGREEMENT <relative-path-to-disagreement.md>
ALL_THEOREMS_HOLE <relative-path-to-theorem-hole.md>
```

- ASCII only, no markdown bold, no emoji, no colon between marker and path.
- Path is relative to repo root.
- Parsed by `src/orchestrators/formalize.py:find_any_marker`.

Orchestrators have a **filesystem fallback** that infers the marker from
the existence of expected artifacts if the agent forgot it.

### Call-id derivation

```python
call_id = hashlib.sha256(f"{library}:{fn_name}:v1".encode()).hexdigest()[:8]
# demo/gcd → "b9c08d6c"  (stable across machines)
```

The Python pipeline uses random UUIDs because property names are not
known in advance; the C pipeline uses the deterministic form because the
manifest fixes `(library, fn)` upfront.

### JSONL "clean record" predicate

```python
clean = (
    record["status"] == "formalized"
    and record["lake_build_ok"]
    and record["translation_check_ok"]
    and any(t["triviality_filter_ok"] and t["lake_build_ok"]
            for t in record["theorems"])
)
```

`tools/export_corpus.py --filter clean` is what produces the training corpus.

### Bug-report filename schema

```
bug_report_<sanitized_target>_<YYYY-MM-DD_HH-MM>_<4hex>.md
```

Parsed by `_BUG_REPORT_FILENAME_RE` in `formalize.py`. Dedup uses only
the `<sanitized_target>` portion (so two agents reporting the same
function get deduped even if timestamp + hash differ).

### Status enum

| Python pipeline | C pipeline | Meaning |
|---|---|---|
| `formalized` | `formalized` | Agent succeeded; orchestrator verified |
| `translation_hole` | `translation_hole` | Feature not translatable (IO, mutation, ...) |
| `translation_disagreement` | `translation_disagreement` | Oracle found ≥1 input where Python/C ≠ Lean |
| `non_json_input_domain` | (n/a — C strategies always JSON) | Hypothesis generates non-serializable |
| `python_non_deterministic` | `c_non_deterministic` | Implementation disagreed with itself |
| (n/a) | `ub_in_strategy_domain` | Can't derive a UB-free strategy |
| (n/a) | `build_failure` | `bash build.sh` failed pre-dispatch |
| `all_theorems_hole` | `all_theorems_hole` | Def builds, but no theorem type-checks |
| `agent_unclear` | `agent_unclear` | Agent didn't emit a marker; no artifacts |

---

## Open work

### Immediate (live-test the C pipeline)

1. **Run the cheapest live test** (option B above) on the existing
   `demo/gcd` artifacts. Confirm a clean record appears in
   `lean-project/c_formalization_results.jsonl`.

2. **If agent prompts misfire**, iterate on `src/prompts/hypo_c.md` and
   `src/prompts/formalize_c.md`. The Python prompts went through ~5
   iterations to stabilize; budget similar for C.

### Pre-flight for the full Policy A sweep

The manifest at `inputs/c-targets/manifest.json` lists 9 functions but
only `demo/gcd.c` exists. Before `python src/orchestrators/run_c.py
inputs/c-targets/manifest.json` (no filters) can succeed, you need:

- `inputs/c-targets/demo/lcm.c` (~20 lines, hand-write)
- `inputs/c-targets/demo/isqrt.c` (~20 lines, hand-write)
- `inputs/c-targets/bitops/bitops.c` (popcount32, clz32, ctz32 — hand-write)
- `inputs/c-targets/xxhash/xxhash.c` (pull from upstream BSD-2 repo)
- `inputs/c-targets/crc32c/crc32c.c` (pull from upstream BSD-3 repo)

### Larger-scope deferred items

- **Real fuzztest harness compilation.** The `harness_<fn>.cc` template
  is generated but never compiled. To activate: `apt install clang
  bazel`, install fuzztest, add a `--use-fuzztest` flag to `run_c.py`.
- **Lean FFI** for direct C↔Lean linking. Currently the oracle is
  subprocess+JSON. FFI would replace the `lake env lean --run` invocation
  with a linked binary. Significant work; deferred.
- **Policy B / Policy C selection schemes** (see `plan.md` for
  definitions). Once Policy A produces clean records, escalate to crawl
  OSS-Fuzz targets or write a `/discover_c` triage subagent.

---

## User preferences (saved to memory; carry forward)

These are durable behavioral rules. Inherit them on a fresh machine:

1. **Clean and minimal code.** Every line must justify itself. When
   adapting an existing file, explicitly list copy/adapt/delete per
   section, with LOC budgets smaller than the original. No defensive
   bloat. No speculative features. Errors propagate loudly — do NOT
   wrap subprocess calls in `try/except` to swallow failures.

2. **Plan files live at project-root `plan.md`,** not in
   `~/.claude/plans/`. After plan-mode approval, copy the harness plan
   to repo root.

3. **`uv` for venv/pip operations,** not plain `python -m venv` / `pip`.

4. **Top-level taxonomy: `src/`, `inputs/`, `output/`.** All code under
   `src/<role>/` (orchestrators/, lib/, tools/, prompts/). User-curated
   inputs under `inputs/`. Pipeline outputs under `output/`. Don't drift
   back to a flat root.

5. **Prompts live under `src/prompts/`.** Orchestrators reference them
   via `REPO_ROOT / "src" / "prompts" / "<name>.md"`.

6. **No Windows-specific tooling.** Project is Linux-only. No WSL
   routing, no `sys.platform` branches, no cp1252 defenses, no
   `.gitattributes` LF-policing.

---

## First-hour gotchas

| Gotcha | Symptom | Fix |
|---|---|---|
| Existing `c_formalization_results.jsonl` record dedups the demo | `formalize_c.py` says "Nothing to do" | `> lean-project/c_formalization_results.jsonl` (truncate) |
| Manifest references missing C sources (lcm.c, isqrt.c, ...) | Agent fails to read file, dispatch wastes ~$0.10 | Filter to `--library demo --fn gcd` until you write the missing files |
| Existing demo artifacts get overwritten by a fresh `run_c.py` dispatch | `git diff` shows the hand-written baseline replaced | `git stash` before dispatch if you want to compare |
| `lake build` fails on Mathlib import | First-time elan didn't fetch oleans | Re-run `python src/tools/setup_lean.py`; check `lean-project/.lake/` exists |
| Agent emits markdown bold around the marker | `status=agent_unclear` even though .lean is on disk | Orchestrator's filesystem fallback recovers it; `marker_inferred_from_filesystem=true` in JSONL. If common, strengthen the prompt's marker discipline |
| `triviality_filter` leaves stale `.olean` | Subsequent `lake env lean --run` imports a tactic-version module | The `_restore_canonical_olean` in `triviality_filter.py` handles this — but if you change the filter's probing logic, preserve that finally-block |
| `output/c-harnesses/<lib>/<call_id>/translation_check_<fn>.py` can't find c_oracle | `ModuleNotFoundError: c_oracle` | Path is now `REPO_ROOT/src/lib/c_oracle.py`; script uses `parents[4]` (4 levels up from the script). If the layout changes again, update both `parents[N]` and the `sys.path.insert` |
| Tests fail with `import formalize` ModuleNotFoundError | `conftest.py` insertion didn't fire | Ensure you're invoking via `pytest`, not `python tests/test_*.py` directly. `conftest.py` is pytest-only |

---

## Files to read first (in order)

1. **`README.md`** — public-facing description + layout diagram
2. **`plan.md`** — current implementation plan with section-by-section
   adaptation rationale (verbose but the source of truth for the C port)
3. **`src/prompts/formalize_c.md`** — what the Stage-2 C agent does, 360 lines
4. **`src/prompts/hypo_c.md`** — what the Stage-1 C agent does, 255 lines
5. **`src/orchestrators/formalize_c.py`** — 562 lines, the C-side Stage-2
   orchestrator. Most reusable logic comes from
   `src/orchestrators/formalize.py` via `import formalize as _f`
6. **`output/c-harnesses/demo/b9c08d6c/`** — the canonical hand-written
   reference. Every agent dispatch must reproduce this shape.
7. **`lean-project/Spec/CProperties/demo/b9c08d6c/Gcd.lean`** — the
   canonical Lean def + theorem block, including the structured
   leading-comment metadata schema

---

## Cost / time estimates

Based on Python-pipeline observed averages with `opus`:

| Run | Cost | Wall time |
|---|---|---|
| Stage 1 per function (`/hypo_c` dispatch) | ~$0.15 | ~60s |
| Stage 2 per function (`/formalize_c` dispatch) | ~$0.25 | ~90s |
| Demo/gcd Stage 2 only (cheapest live test) | ~$0.25 | ~2 min |
| Full Stage 1+2 on one function | ~$0.40 | ~3 min |
| Policy A full sweep (9 functions, --max-workers 4) | ~$3.60 | ~22 min |

Use `--model sonnet` for ~3-5x cost savings if dispatch failures are
suspected to be cheap to retry; use `--model opus` when prompt-iteration
or theorem-quality matters.

---

## Architectural invariants — don't break these

- **The orchestrator re-verifies everything the agent claims.** It
  re-runs `lake build`, `_run_oracle_script`, and the triviality filter
  independently. Don't trust the agent's marker without verification.
- **The two orchestrators share infrastructure.** `formalize_c.py`
  `import`s `formalize` for marker parsing, theorem extraction,
  metadata parsing, lake build helper, oracle script runner, bug-report
  dedup, and `regenerate_spec_root`. If you change a helper in
  `formalize.py`, the C side inherits it.
- **`Spec.lean` regenerates on every run.** Don't hand-edit it. The
  sentinel block (`-- IMPORTS_BEGIN` ... `-- IMPORTS_END`) is rewritten
  by `regenerate_spec_root`, which now walks both
  `Spec/Properties/` and `Spec/CProperties/`.
- **The differential oracle is load-bearing.** Never accept a
  translation that hasn't passed it. The Lean def is kept in
  the corpus only when 200/200 Hypothesis-generated inputs agree across
  the two languages.

---

If you've read this far, you have everything needed. Start with the
sanity check from "First commands to run" section A. If those all pass,
proceed to the cheapest live test in section B.
