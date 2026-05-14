"""Integration tests for the equivalence oracle.

These tests construct a real (tiny) Lean def + runner, write a real
Python oracle script, and run them together to verify the
orchestrator's `_run_oracle_script` function returns the documented
exit codes for each scenario.

This is the load-bearing integration test: if the oracle plumbing is
broken, the entire pipeline produces meaningless data.

Performance: each test spawns `lake env lean --run`, which compiles the
runner on first invocation (~5-10s). We pre-build the Square module so
only the runner needs JIT compilation. Total test time: ~1 minute.

All tests are skipped if `lake` is not on PATH.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest


import formalize  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
LEAN_PROJECT_DIR = REPO_ROOT / "lean-project"
PROPERTIES_DIR = LEAN_PROJECT_DIR / "Spec" / "Properties"

NEEDS_LAKE = pytest.mark.skipif(
    shutil.which("lake") is None,
    reason="lake not on PATH; run utils/setup_lean.py first",
)

ORACLE_TEST_NS = "Spec.Properties._OracleTest"


@pytest.fixture
def oracle_test_dir():
    """Per-test directory under Spec/Properties/_OracleTest/. Lean files
    and the oracle Python script live together for simplicity in tests."""
    lean_dir = PROPERTIES_DIR / "_OracleTest"
    lean_dir.mkdir(parents=True, exist_ok=True)
    aux_dir = lean_dir / "aux"
    aux_dir.mkdir(exist_ok=True)
    yield (lean_dir, aux_dir)
    shutil.rmtree(lean_dir, ignore_errors=True)


def _write_square_files(lean_dir: Path, *, wrong: bool = False) -> None:
    """Write Square.lean and Square_Runner.lean, then `lake build` the
    Square module so the runner can import it.

    `wrong=True` flips the def to `n + n` so the oracle should detect a
    disagreement against Python's `n * n`.

    Note: avoiding `String.trim` in the runner because Lean 4.30 prints
    a deprecation warning to stdout that contaminates the JSON output.
    `Lean.Json.parse` accepts surrounding whitespace natively.
    """
    def_body = "n + n" if wrong else "n * n"

    (lean_dir / "Square.lean").write_text(
        f"namespace {ORACLE_TEST_NS}.Square\n\n"
        f"def square (n : Int) : Int := {def_body}\n\n"
        f"end {ORACLE_TEST_NS}.Square\n",
        encoding="utf-8",
    )

    runner = textwrap.dedent(f"""
        import {ORACLE_TEST_NS}.Square
        import Lean.Data.Json

        open Lean (Json fromJson? toJson)
        open {ORACLE_TEST_NS}.Square

        def main : IO Unit := do
          let stdin <- IO.getStdin
          let stdout <- IO.getStdout
          let mut keepGoing := true
          while keepGoing do
            let line <- stdin.getLine
            if line.isEmpty then
              keepGoing := false
            else
              match Json.parse line with
              | .error _ => keepGoing := false
              | .ok j =>
                match (fromJson? j : Except String Int) with
                | .error e => stdout.putStrLn s!"DECODE_ERROR: {{e}}"
                | .ok n =>
                  stdout.putStrLn (toJson (square n)).compress
                stdout.flush
    """).lstrip()
    (lean_dir / "Square_Runner.lean").write_text(runner, encoding="utf-8")

    # `lake env lean --run` does NOT build dependencies, so we build
    # Square explicitly before any test can run the runner.
    build = subprocess.run(
        ["lake", "build", f"{ORACLE_TEST_NS}.Square"],
        cwd=str(LEAN_PROJECT_DIR),
        capture_output=True, text=True, timeout=120,
    )
    if build.returncode != 0:
        raise RuntimeError(
            f"Failed to build {ORACLE_TEST_NS}.Square:\n"
            f"stdout: {build.stdout}\nstderr: {build.stderr}"
        )


def _write_oracle_script(
    aux_dir: Path,
    fn_name: str,
    *,
    n_examples: int = 5,
    python_nondeterministic: bool = False,
    non_json_input: bool = False,
) -> Path:
    """Write a real `translation_check_<fn>.py` script.

    The script lives in `aux_dir` and uses paths relative to it. We
    build it from a fixed template (with NO indentation tricks) so that
    f-string interpolation can't corrupt Python indentation.

    Modes:
      - default: Python `square(n) == n * n`. Agrees with the correct
        Lean def (exit 0); disagrees with the wrong one (exit 1).
      - python_nondeterministic: Python returns different values on
        repeated calls (exit 3).
      - non_json_input: Hypothesis strategy yields a non-JSON sample
        (exit 2).
    """
    runner_file = LEAN_PROJECT_DIR / "Spec/Properties/_OracleTest/Square_Runner.lean"

    if non_json_input:
        sample_expr = "{1, 2, 3}  # a set is not JSON-serializable"
    else:
        sample_expr = "42"

    if python_nondeterministic:
        square_body = textwrap.dedent("""
            _counter[n] = _counter.get(n, 0) + 1
            if _counter[n] == 2:
                return n * n + 1  # different on second call
            return n * n
        """).strip()
        state_decl = "_counter = {}"
    else:
        square_body = "return n * n"
        state_decl = ""

    # We construct the script as a single static template. Anything
    # that varies (state declaration, body of `square`, sample expr)
    # gets injected at fixed indent levels using str.format with
    # explicit indentation already in the substitution.
    body_indented = textwrap.indent(square_body, "    ")

    script_source = f'''\
"""Oracle for {fn_name} -- test fixture, see test_oracle_dispatch.py."""
import json
import subprocess
import sys
from pathlib import Path

LEAN_PROJECT = Path({str(LEAN_PROJECT_DIR)!r})
RUNNER_FILE = Path({str(runner_file)!r})
N_EXAMPLES = {n_examples}

{state_decl}

def square(n):
{body_indented}


def main():
    # 1. JSON-serializability check on a strategy sample.
    sample = {sample_expr}
    try:
        json.dumps(sample)
    except TypeError as e:
        Path("translation_hole_{fn_name}.md").write_text(
            f"**Reason**: non_json_input_domain\\n\\n{{e}}"
        )
        sys.exit(2)

    # 2. Non-determinism check: call Python twice on each input.
    inputs = list(range(N_EXAMPLES))
    for n in inputs:
        a = square(n)
        b = square(n)
        if a != b:
            Path("translation_hole_{fn_name}.md").write_text(
                f"**Reason**: python_non_deterministic\\n\\nInput {{n}}: {{a}} != {{b}}"
            )
            sys.exit(3)

    # 3. Spawn the Lean runner and compare outputs.
    proc = subprocess.Popen(
        ["lake", "env", "lean", "--run", str(RUNNER_FILE)],
        cwd=str(LEAN_PROJECT),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    disagreements = []
    for n in inputs:
        py_out = square(n)
        proc.stdin.write(json.dumps(n) + "\\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            proc.kill()
            print(f"runner died before input {{n}}", file=sys.stderr)
            sys.exit(99)
        try:
            lean_out = json.loads(line.strip())
        except json.JSONDecodeError:
            proc.kill()
            print(f"non-JSON output: {{line!r}}", file=sys.stderr)
            sys.exit(98)
        if py_out != lean_out:
            disagreements.append((n, py_out, lean_out))

    proc.stdin.close()
    proc.wait(timeout=30)

    if disagreements:
        Path("translation_disagreement_{fn_name}.md").write_text(
            "# Translation disagreement\\n\\n"
            + "\\n".join(
                f"- input={{i}} python={{p}} lean={{l}}"
                for (i, p, l) in disagreements
            )
        )
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
'''
    script = aux_dir / f"translation_check_{fn_name}.py"
    script.write_text(script_source, encoding="utf-8")
    return script


@NEEDS_LAKE
class TestRunOracleScript:
    def test_agreement_exits_zero(self, oracle_test_dir):
        lean_dir, aux_dir = oracle_test_dir
        _write_square_files(lean_dir, wrong=False)
        _write_oracle_script(aux_dir, "square")

        rc, stdout, stderr = formalize._run_oracle_script(aux_dir, "square")
        assert rc == 0, (
            f"expected exit 0 (agreement), got {rc}\n"
            f"stdout: {stdout}\nstderr: {stderr}"
        )

    def test_disagreement_exits_one_and_writes_hole(self, oracle_test_dir):
        lean_dir, aux_dir = oracle_test_dir
        _write_square_files(lean_dir, wrong=True)  # n+n != n*n
        _write_oracle_script(aux_dir, "square")

        rc, stdout, stderr = formalize._run_oracle_script(aux_dir, "square")
        assert rc == 1, (
            f"expected exit 1 (disagreement), got {rc}\n"
            f"stdout: {stdout}\nstderr: {stderr}"
        )
        disagreement = aux_dir / "translation_disagreement_square.md"
        assert disagreement.exists(), "disagreement file should be written"
        text = disagreement.read_text(encoding="utf-8")
        assert "Translation disagreement" in text
        # `square 2` = 4 (Python) vs `2 + 2` = 4 actually agrees on n=2
        # but disagrees for n=0,1,3,4. So we expect at least one entry.
        assert "input=" in text

    def test_non_deterministic_python_exits_three(self, oracle_test_dir):
        lean_dir, aux_dir = oracle_test_dir
        _write_square_files(lean_dir, wrong=False)
        _write_oracle_script(aux_dir, "square", python_nondeterministic=True)

        rc, stdout, stderr = formalize._run_oracle_script(aux_dir, "square")
        assert rc == 3, (
            f"expected exit 3 (python_non_deterministic), got {rc}\n"
            f"stdout: {stdout}\nstderr: {stderr}"
        )
        hole = aux_dir / "translation_hole_square.md"
        assert hole.exists()
        assert "python_non_deterministic" in hole.read_text(encoding="utf-8")

    def test_non_json_input_exits_two(self, oracle_test_dir):
        lean_dir, aux_dir = oracle_test_dir
        _write_square_files(lean_dir, wrong=False)
        _write_oracle_script(aux_dir, "square", non_json_input=True)

        rc, stdout, stderr = formalize._run_oracle_script(aux_dir, "square")
        assert rc == 2, (
            f"expected exit 2 (non_json_input_domain), got {rc}\n"
            f"stdout: {stdout}\nstderr: {stderr}"
        )
        hole = aux_dir / "translation_hole_square.md"
        assert hole.exists()
        assert "non_json_input_domain" in hole.read_text(encoding="utf-8")

    def test_missing_oracle_script_returns_minus_one(self, oracle_test_dir):
        _, aux_dir = oracle_test_dir
        rc, stdout, stderr = formalize._run_oracle_script(aux_dir, "absent_fn")
        assert rc == -1
        assert "not found" in stderr
