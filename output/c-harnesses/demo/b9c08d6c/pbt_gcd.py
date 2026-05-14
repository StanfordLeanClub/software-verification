"""Property-based tests for the C `gcd` function.

This is the bootstrap implementation of what fuzztest's harness_gcd.cc
expresses in fuzztest syntax. We drive the C function via a subprocess
that speaks line-delimited JSON-IPC (see gcd_runner_main.c).

UB-free domain: inputs in [INT32_MIN+1, INT32_MAX] (the lower bound
excludes INT32_MIN itself because the gcd implementation negates negative
inputs, and `-INT32_MIN` overflows under signed-int wraparound semantics).

Properties tested:
  1. gcd(a, b) == gcd(b, a)                (commutativity)
  2. gcd(a, b) >= 0                         (non-negativity)
  3. gcd(a, b) divides a AND divides b      (divisor property)
  4. gcd(a, 0) == |a|                       (identity at zero)
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from hypothesis import given, settings, strategies as st

HERE = Path(__file__).resolve().parent
RUNNER = HERE / "gcd_runner"

# UB-free strategy: exclude INT32_MIN to avoid signed-negation overflow.
i32_safe = st.integers(min_value=-(2**31) + 1, max_value=(2**31) - 1)


def _spawn_runner() -> subprocess.Popen:
    return subprocess.Popen(
        [str(RUNNER)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )


def _call(proc: subprocess.Popen, a: int, b: int) -> int:
    """Send one pair to the C runner and read back one result."""
    line = json.dumps([a, b])
    proc.stdin.write(line + "\n")
    proc.stdin.flush()
    out = proc.stdout.readline().strip()
    return int(out)


PROC = _spawn_runner()


@given(i32_safe, i32_safe)
@settings(max_examples=200, deadline=None)
def test_gcd_commutative(a: int, b: int) -> None:
    assert _call(PROC, a, b) == _call(PROC, b, a)


@given(i32_safe, i32_safe)
@settings(max_examples=200, deadline=None)
def test_gcd_non_negative(a: int, b: int) -> None:
    assert _call(PROC, a, b) >= 0


@given(i32_safe, i32_safe)
@settings(max_examples=200, deadline=None)
def test_gcd_divides_both(a: int, b: int) -> None:
    g = _call(PROC, a, b)
    if g == 0:
        assert a == 0 and b == 0
    else:
        assert a % g == 0
        assert b % g == 0


@given(i32_safe)
@settings(max_examples=200, deadline=None)
def test_gcd_identity_at_zero(a: int) -> None:
    assert _call(PROC, a, 0) == abs(a)


if __name__ == "__main__":
    test_gcd_commutative()
    test_gcd_non_negative()
    test_gcd_divides_both()
    test_gcd_identity_at_zero()
    print("OK: 4 properties passed")
