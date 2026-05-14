"""Behavioural equivalence oracle for the C gcd function vs the Lean Gcd def.

Compares outputs on 200 Hypothesis-generated (a, b) pairs.

UB-free domain: inputs in [INT32_MIN+1, INT32_MAX] (the lower bound
excludes INT32_MIN to avoid signed-negation overflow in the C function).

Exit codes:
  0 -- all inputs agreed
  1 -- at least one disagreement; translation_disagreement_gcd.md written
  2 -- (not used here; gcd inputs are always JSON-serializable)
  3 -- C function disagreed with itself on some input;
       translation_hole_gcd.md written with reason c_non_deterministic
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from hypothesis import strategies as st

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO_ROOT / "src" / "lib"))

import c_oracle  # noqa: E402

HERE = Path(__file__).resolve().parent
C_RUNNER = HERE / "gcd_runner"
LEAN_PROJECT = REPO_ROOT / "lean-project"
RUNNER_MODULE = "Spec/CProperties/demo/b9c08d6c/Gcd_Runner.lean"

N_EXAMPLES = int(os.environ.get("ORACLE_EXAMPLES", "200"))

i32_safe = st.integers(min_value=-(2**31) + 1, max_value=(2**31) - 1)
STRATEGY = st.tuples(i32_safe, i32_safe)


def main() -> int:
    examples = c_oracle.collect_examples(STRATEGY, N_EXAMPLES)

    # Phase: non-determinism probe (A1b). Spawn the C runner once,
    # feed every example twice in alternation, and confirm the two
    # outputs always match.
    c_proc = c_oracle.spawn_c_runner(C_RUNNER)
    nondet_input = None
    nondet_pair = None
    for args in examples:
        line = json.dumps(list(args))
        c_proc.stdin.write(line + "\n")
        c_proc.stdin.write(line + "\n")
        c_proc.stdin.flush()
        r1 = c_proc.stdout.readline().strip()
        r2 = c_proc.stdout.readline().strip()
        if r1 != r2:
            nondet_input = list(args)
            nondet_pair = (r1, r2)
            break
    c_proc.stdin.close()
    c_proc.wait(timeout=5)

    if nondet_input is not None:
        hole_path = HERE / "translation_hole_gcd.md"
        hole_path.write_text(
            "# Translation hole: gcd\n\n"
            "**Library**: demo\n"
            "**Call ID**: b9c08d6c\n"
            "**Reason**: c_non_deterministic\n\n"
            "## What could not be translated\n"
            f"C `gcd({nondet_input[0]}, {nondet_input[1]})` returned "
            f"{nondet_pair[0]!r} then {nondet_pair[1]!r} on consecutive calls.\n\n"
            "## Why\n"
            "C function is non-deterministic (hole A1b).\n",
            encoding="utf-8",
        )
        return 3

    # Phase: differential test. Spawn both runners and drive examples
    # through them in parallel.
    c_proc = c_oracle.spawn_c_runner(C_RUNNER)
    lean_proc = c_oracle.spawn_lean_runner(LEAN_PROJECT, RUNNER_MODULE)

    n_run, disagreements = c_oracle.differential_run(
        examples, c_proc, lean_proc, max_disagreements=10
    )

    c_proc.stdin.close()
    lean_proc.stdin.close()
    c_proc.wait(timeout=5)
    lean_proc.wait(timeout=5)

    if disagreements:
        report_path = HERE / "translation_disagreement_gcd.md"
        lines = [
            "# Translation disagreement: gcd\n",
            "\n**Library**: demo  **Call ID**: b9c08d6c\n",
            f"\n## Diverging inputs ({len(disagreements)} of up to 10 shown)\n",
        ]
        for d in disagreements:
            a, b = d.inputs
            lines.append(
                f"\n- `gcd({a}, {b})` -> C `{d.c_output}`, Lean `{d.lean_output}`"
            )
        report_path.write_text("".join(lines), encoding="utf-8")
        print(
            f"DISAGREEMENT: {len(disagreements)} inputs diverged of {n_run} run. "
            f"See {report_path.name}",
            file=sys.stderr,
        )
        return 1

    print(f"OK: {n_run} examples all agreed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
