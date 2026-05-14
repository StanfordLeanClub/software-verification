"""Shared helpers for C ↔ Lean differential oracles.

Used by per-function `translation_check_<fn>.py` scripts under
`c-harnesses/<lib>/<call_id>/`. Provides:

* `spawn_c_runner(binary_path)` — subprocess for the C side.
* `spawn_lean_runner(lean_project, runner_file)` — subprocess for the
  Lean side via `lake env lean --run`.
* `compare_outputs(a, b)` — language-independent equality with the
  NaN-equals-NaN convention from the Python project.
* `differential_test(strategy, c_proc, lean_proc, n_examples)` — drives
  Hypothesis-collected inputs through both subprocesses and collects
  disagreements.

The factoring keeps per-function oracle scripts small (~80 lines).
"""
from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from hypothesis import given, settings, strategies as st


def spawn_c_runner(binary_path: Path) -> subprocess.Popen:
    """Spawn the compiled C runner. Reads line-delimited JSON from stdin
    and writes line-delimited JSON to stdout."""
    return subprocess.Popen(
        [str(binary_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )


def spawn_lean_runner(lean_project: Path, runner_module_path: str) -> subprocess.Popen:
    """Spawn `lake env lean --run <runner_module_path>` from the
    lean_project directory. The runner module path is relative to the
    project, e.g. 'Spec/CProperties/demo/b9c08d6c/Gcd_Runner.lean'."""
    return subprocess.Popen(
        ["lake", "env", "lean", "--run", runner_module_path],
        cwd=str(lean_project),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )


def compare_outputs(a: Any, b: Any) -> bool:
    """Language-independent equality used by both Python↔Lean and
    C↔Lean oracles. Implements the project's NaN-equals-NaN convention
    (deliberate divergence from Python's `==` and `math.isclose`)."""
    if isinstance(a, float) or isinstance(b, float):
        if isinstance(a, float) and isinstance(b, float):
            if math.isnan(a) and math.isnan(b):
                return True
            if math.isnan(a) or math.isnan(b):
                return False
            return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
        return False
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(compare_outputs(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a.keys()) != set(b.keys()):
            return False
        return all(compare_outputs(a[k], b[k]) for k in a)
    return a == b


def collect_examples(strategy: st.SearchStrategy, n: int) -> list:
    """Pre-collect `n` Hypothesis-generated inputs into a list. Mirrors
    the pattern in the Python project's translation_check scripts: the
    Lean subprocess is long-lived, so we generate first then iterate
    rather than wrapping the comparison in @given."""
    examples = []

    @given(strategy)
    @settings(max_examples=n, deadline=None)
    def _collect(args):
        examples.append(args)
    _collect()
    return examples


@dataclass(frozen=True)
class Disagreement:
    inputs: tuple
    c_output: Any
    lean_output: Any


def differential_run(
    examples: Iterable[tuple],
    c_proc: subprocess.Popen,
    lean_proc: subprocess.Popen,
    encode_input: Callable[[tuple], str] = lambda args: json.dumps(list(args)),
    max_disagreements: int = 10,
) -> tuple[int, list[Disagreement]]:
    """Drive `examples` through both runners, comparing outputs.

    Returns `(n_examples_run, disagreements)`. Stops collecting more
    disagreements after `max_disagreements` but still consumes all
    inputs so both subprocesses see balanced pipes.

    Errors from either subprocess (`PARSE_ERROR:` or `DECODE_ERROR:`
    strings) are surfaced as raises — those indicate the runner is
    broken, not a translation disagreement. The caller decides what
    status to record. Per the project rule against try/except hiding,
    we do not swallow these."""
    disagreements: list[Disagreement] = []
    n_run = 0
    for args in examples:
        line = encode_input(args)
        c_proc.stdin.write(line + "\n")
        c_proc.stdin.flush()
        lean_proc.stdin.write(line + "\n")
        lean_proc.stdin.flush()

        c_line = c_proc.stdout.readline().strip()
        lean_line = lean_proc.stdout.readline().strip()

        if c_line.startswith('"PARSE_ERROR') or c_line.startswith('"DECODE_ERROR'):
            raise RuntimeError(f"C runner error on input {line!r}: {c_line}")
        if lean_line.startswith('"PARSE_ERROR') or lean_line.startswith('"DECODE_ERROR'):
            raise RuntimeError(f"Lean runner error on input {line!r}: {lean_line}")

        c_out = json.loads(c_line)
        lean_out = json.loads(lean_line)

        if not compare_outputs(c_out, lean_out):
            if len(disagreements) < max_disagreements:
                disagreements.append(Disagreement(tuple(args), c_out, lean_out))
        n_run += 1
    return n_run, disagreements
