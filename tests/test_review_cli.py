"""Tests for formalize_review.

We invoke `formalize_review` as a Python module via subprocess so the
argparse CLI plumbing is also exercised. Each test gets its own tmp
JSONL fixture so concurrent test invocations can't interfere.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest


import formalize_review  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


def _clean_record(*, call_id: str, prop: str, theorem_name: str = "thm",
                  theorem_type: str = "pbt_mined",
                  verdict: str | None = None,
                  reviewed: bool = False) -> dict:
    return {
        "package": "test",
        "call_id": call_id,
        "property_name": prop,
        "python_function": "test.fn",
        "source_path": "/dev/null",
        "status": "formalized",
        "lake_build_ok": True,
        "translation_check_ok": True,
        "translation_check_examples": 200,
        "theorems": [
            {"name": theorem_name, "theorem_type": theorem_type,
             "lake_build_ok": True, "triviality_filter_ok": True,
             "discharged_by": None},
        ],
        "human_reviewed": reviewed,
        "human_review_verdict": verdict,
        "human_review_notes": None,
    }


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in records:
            json.dump(r, f)
            f.write("\n")


def _run_cli(jsonl: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "src" / "tools" / "formalize_review.py"),
         "--results-jsonl", str(jsonl), *args],
        capture_output=True, text=True, timeout=30,
    )


# ---------------------------------------------------------------------------
# In-process helper tests (direct API, no subprocess overhead)
# ---------------------------------------------------------------------------


class TestIsCleanPredicate:
    """The local copy of `_is_clean` in formalize_review must agree with
    export_corpus.`_is_clean`. If they drift, downstream filtering
    becomes inconsistent."""

    def test_clean_record(self):
        r = _clean_record(call_id="a", prop="p")
        assert formalize_review._is_clean(r) is True

    def test_failing_lake_build_not_clean(self):
        r = _clean_record(call_id="a", prop="p")
        r["lake_build_ok"] = False
        assert formalize_review._is_clean(r) is False

    def test_failing_oracle_not_clean(self):
        r = _clean_record(call_id="a", prop="p")
        r["translation_check_ok"] = False
        assert formalize_review._is_clean(r) is False

    def test_all_trivial_theorems_not_clean(self):
        r = _clean_record(call_id="a", prop="p")
        r["theorems"] = [
            {"name": "t1", "theorem_type": "pbt_mined",
             "lake_build_ok": True, "triviality_filter_ok": False,
             "discharged_by": "decide"},
        ]
        assert formalize_review._is_clean(r) is False

    def test_hole_not_clean(self):
        r = _clean_record(call_id="a", prop="p")
        r["status"] = "translation_hole"
        assert formalize_review._is_clean(r) is False


# ---------------------------------------------------------------------------
# CLI subcommand tests
# ---------------------------------------------------------------------------


class TestSample:
    def test_returns_unreviewed_clean_records(self, tmp_path):
        jsonl = tmp_path / "r.jsonl"
        _write_jsonl(jsonl, [
            _clean_record(call_id="a", prop="p1"),
            _clean_record(call_id="b", prop="p2"),
            _clean_record(call_id="c", prop="p3", reviewed=True, verdict="correct"),
        ])
        proc = _run_cli(jsonl, "sample", "--n", "10", "--seed", "0")
        assert proc.returncode == 0
        # Only a and b are unreviewed.
        assert "p1" in proc.stdout
        assert "p2" in proc.stdout
        assert "p3" not in proc.stdout

    def test_empty_pool_message(self, tmp_path):
        jsonl = tmp_path / "r.jsonl"
        _write_jsonl(jsonl, [
            _clean_record(call_id="a", prop="p1", reviewed=True, verdict="correct"),
        ])
        proc = _run_cli(jsonl, "sample", "--n", "10")
        assert proc.returncode == 0
        assert "No unreviewed" in proc.stdout

    def test_n_cap(self, tmp_path):
        jsonl = tmp_path / "r.jsonl"
        _write_jsonl(jsonl, [
            _clean_record(call_id=f"c{i}", prop=f"p{i}") for i in range(10)
        ])
        proc = _run_cli(jsonl, "sample", "--n", "3", "--seed", "0")
        # Output has one line per picked record.
        lines = [l for l in proc.stdout.splitlines() if l.strip()]
        assert len(lines) == 3

    def test_stratifies_by_theorem_type(self, tmp_path):
        jsonl = tmp_path / "r.jsonl"
        _write_jsonl(jsonl, [
            _clean_record(call_id="a", prop="pa", theorem_type="pbt_mined"),
            _clean_record(call_id="b", prop="pb", theorem_type="pbt_mined"),
            _clean_record(call_id="c", prop="pc", theorem_type="pbt_mined"),
            _clean_record(call_id="d", prop="pd", theorem_type="algebraic"),
        ])
        proc = _run_cli(jsonl, "sample", "--n", "2", "--seed", "42")
        # With stratification, n=2 should cover both buckets if possible.
        lines = [l for l in proc.stdout.splitlines() if l.strip()]
        assert len(lines) == 2
        types = {line.split("[bucket: ")[1].rstrip("]") for line in lines}
        assert types == {"pbt_mined", "algebraic"}


class TestMark:
    def test_updates_record_atomically(self, tmp_path):
        jsonl = tmp_path / "r.jsonl"
        _write_jsonl(jsonl, [
            _clean_record(call_id="a", prop="p1"),
            _clean_record(call_id="b", prop="p2"),
        ])
        proc = _run_cli(jsonl, "mark", "a", "p1",
                        "--verdict", "correct", "--notes", "great")
        assert proc.returncode == 0
        assert "Updated 1 record" in proc.stdout

        # Verify the JSONL was actually updated.
        records = [json.loads(l) for l in jsonl.read_text(encoding="utf-8").splitlines() if l.strip()]
        a_rec = next(r for r in records if r["call_id"] == "a")
        b_rec = next(r for r in records if r["call_id"] == "b")
        assert a_rec["human_reviewed"] is True
        assert a_rec["human_review_verdict"] == "correct"
        assert a_rec["human_review_notes"] == "great"
        assert b_rec["human_reviewed"] is False

    def test_missing_record_exits_nonzero(self, tmp_path):
        jsonl = tmp_path / "r.jsonl"
        _write_jsonl(jsonl, [_clean_record(call_id="a", prop="p1")])
        proc = _run_cli(jsonl, "mark", "missing_cid", "missing_prop",
                        "--verdict", "correct")
        assert proc.returncode != 0
        assert "No record found" in proc.stderr

    def test_invalid_verdict_rejected(self, tmp_path):
        jsonl = tmp_path / "r.jsonl"
        _write_jsonl(jsonl, [_clean_record(call_id="a", prop="p1")])
        proc = _run_cli(jsonl, "mark", "a", "p1", "--verdict", "bogus")
        assert proc.returncode != 0
        # argparse choices validator rejects before our code runs;
        # either message is acceptable.
        combined = proc.stdout + proc.stderr
        assert "bogus" in combined or "choices" in combined.lower() or "invalid choice" in combined.lower()

    def test_atomic_write_no_leftover_tmp(self, tmp_path):
        jsonl = tmp_path / "r.jsonl"
        _write_jsonl(jsonl, [_clean_record(call_id="a", prop="p1")])
        _run_cli(jsonl, "mark", "a", "p1", "--verdict", "correct")
        assert not jsonl.with_suffix(".jsonl.tmp").exists()


class TestStats:
    def test_counts_by_verdict_bucket(self, tmp_path):
        jsonl = tmp_path / "r.jsonl"
        _write_jsonl(jsonl, [
            _clean_record(call_id="a", prop="pa", theorem_type="pbt_mined",
                          reviewed=True, verdict="correct"),
            _clean_record(call_id="b", prop="pb", theorem_type="pbt_mined",
                          reviewed=True, verdict="incorrect"),
            _clean_record(call_id="c", prop="pc", theorem_type="algebraic",
                          reviewed=True, verdict="correct"),
            _clean_record(call_id="d", prop="pd", theorem_type="algebraic"),
            # unreviewed
        ])
        proc = _run_cli(jsonl, "stats")
        assert proc.returncode == 0
        out = proc.stdout
        assert "Clean records:" in out
        assert "Reviewed (clean only):" in out
        # All three reviewed records should show up.
        assert "correct" in out
        assert "incorrect" in out
        # Per-bucket section
        assert "pbt_mined" in out
        assert "algebraic" in out


class TestShow:
    def test_displays_record(self, tmp_path):
        jsonl = tmp_path / "r.jsonl"
        _write_jsonl(jsonl, [_clean_record(call_id="abc12345", prop="test_x")])
        proc = _run_cli(jsonl, "show", "abc12345", "test_x")
        assert proc.returncode == 0
        assert "abc12345" in proc.stdout
        assert "test_x" in proc.stdout
        assert "Theorems:" in proc.stdout

    def test_missing_record_exits_nonzero(self, tmp_path):
        jsonl = tmp_path / "r.jsonl"
        _write_jsonl(jsonl, [_clean_record(call_id="a", prop="p1")])
        proc = _run_cli(jsonl, "show", "missing", "missing")
        assert proc.returncode != 0

    def test_null_python_function_doesnt_crash(self, tmp_path):
        # Regression: a record with python_function=null was crashing
        # the matcher because `None.split(...)` raises AttributeError.
        jsonl = tmp_path / "r.jsonl"
        r = _clean_record(call_id="a", prop="p1")
        r["python_function"] = None
        _write_jsonl(jsonl, [r])
        proc = _run_cli(jsonl, "show", "a", "p1")
        assert proc.returncode == 0, proc.stderr
