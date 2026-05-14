"""
Behavioural equivalence oracle for math.isclose.

Compares Python math.isclose(a, b, rel_tol, abs_tol) with Lean Isclose on
Hypothesis-generated inputs. Inputs MUST be JSON-serializable (project policy
see lean-project/README.md hole A1).

Comparison policy:
- bool: exact equality (True == True, False == False).
- float inputs: JSON round-trip with json.dumps/json.loads (no NaN/inf in strategy).

Exit codes:
  0 -- all inputs agreed
  1 -- at least one disagreement; translation_disagreement_isclose.md written
  2 -- strategy produced non-JSON-serializable inputs; translation_hole_isclose.md written
  3 -- Python f disagreed with itself on at least one input;
      translation_hole_isclose.md written with reason python_non_deterministic
"""

import json
import math
import os
import subprocess
import sys
from pathlib import Path

from hypothesis import given, settings, HealthCheck, strategies as st

LEAN_PROJECT = Path(__file__).resolve().parents[5] / "lean-project"
RUNNER_FILE = "Spec/Properties/statistics/ada0ee0f/Isclose_Runner.lean"
AUX_DIR = Path(__file__).resolve().parent
N_EXAMPLES = int(os.environ.get("ORACLE_EXAMPLES", "200"))

finite_floats = st.floats(
    min_value=-1e10, max_value=1e10,
    allow_nan=False, allow_infinity=False,
)
pos_tols = st.floats(
    min_value=0.0, max_value=1.0,
    allow_nan=False, allow_infinity=False,
)
STRATEGY = st.tuples(finite_floats, finite_floats, pos_tols, pos_tols)


def python_f(args):
    a, b, rel_tol, abs_tol = args
    return math.isclose(a, b, rel_tol=rel_tol, abs_tol=abs_tol)


_sample = [None]

@given(STRATEGY)
@settings(max_examples=1, suppress_health_check=[HealthCheck.too_slow])
def _get_sample(args):
    _sample[0] = args

_get_sample()

try:
    json.dumps(list(_sample[0]))
except TypeError as exc:
    hole_path = AUX_DIR / "translation_hole_isclose.md"
    hole_path.write_text(
        "# Translation hole: isclose\n\n"
        "**Package**: statistics\n"
        "**Call ID**: ada0ee0f\n"
        "**Reason**: non_json_input_domain\n\n"
        "## What could not be translated\n"
        f"json.dumps raised TypeError: {exc}\n\n"
        "## Why\n"
        "Strategy produces values that are not JSON-serializable (hole A1).\n\n"
        "## What WAS captured (if anything)\n"
        "Nothing -- full oracle requires JSON-serializable inputs.\n",
        encoding="utf-8",
    )
    sys.exit(2)


examples = []

@given(STRATEGY)
@settings(
    max_examples=N_EXAMPLES,
    suppress_health_check=[HealthCheck.too_slow],
)
def _collect(args):
    examples.append(args)

_collect()


for args in examples:
    r1 = python_f(args)
    r2 = python_f(args)
    if r1 != r2:
        hole_path = AUX_DIR / "translation_hole_isclose.md"
        hole_path.write_text(
            "# Translation hole: isclose\n\n"
            "**Package**: statistics\n"
            "**Call ID**: ada0ee0f\n"
            "**Reason**: python_non_deterministic\n\n"
            "## What could not be translated\n"
            f"math.isclose({args!r}) returned {r1!r} then {r2!r}.\n\n"
            "## Why\n"
            "Python function is non-deterministic (hole A1b).\n\n"
            "## What WAS captured (if anything)\n"
            "Nothing -- oracle requires deterministic Python behaviour.\n",
            encoding="utf-8",
        )
        sys.exit(3)


proc = subprocess.Popen(
    ["lake", "env", "lean", "--run", RUNNER_FILE],
    cwd=str(LEAN_PROJECT),
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
    bufsize=1,
)

disagreements = []

for args in examples:
    a, b, rel_tol, abs_tol = args
    py_result = python_f(args)
    json_in = json.dumps([a, b, rel_tol, abs_tol])
    proc.stdin.write(json_in + "\n")
    proc.stdin.flush()
    lean_line = proc.stdout.readline().strip()
    if lean_line.startswith('"' + "PARSE_ERROR") or lean_line.startswith('"' + "DECODE_ERROR"):
        print(f"Lean runner error on input {json_in!r}: {lean_line}", file=sys.stderr)
        proc.stdin.close()
        proc.terminate()
        sys.exit(1)
    lean_result = json.loads(lean_line)
    if py_result != lean_result:
        disagreements.append({
            "input": [a, b, rel_tol, abs_tol],
            "python": py_result,
            "lean": lean_result,
        })
        if len(disagreements) >= 10:
            break

proc.stdin.close()
proc.terminate()
proc.wait()

if disagreements:
    report_path = AUX_DIR / "translation_disagreement_isclose.md"
    lines = [
        "# Translation disagreement: isclose\n",
        "\n**Package**: statistics  **Call ID**: ada0ee0f\n",
        "\n## Diverging inputs (up to 10)\n",
    ]
    for d in disagreements:
        a, b, rt, at_ = d["input"]
        lines.append(
            f"\n- `math.isclose({a}, {b}, rel_tol={rt}, abs_tol={at_})`"
            f" -> Python `{d['python']}`, Lean `{d['lean']}`"
        )
    report_path.write_text("".join(lines), encoding="utf-8")
    print(
        f"DISAGREEMENT: {len(disagreements)} inputs diverged. See {report_path.name}",
        file=sys.stderr,
    )
    sys.exit(1)

print(f"OK: {len(examples)} examples all agreed.")
sys.exit(0)
