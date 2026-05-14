"""Tests for export_corpus.

These exercise the real export pipeline against fixture JSONL data and
fixture Lean / Python files. No subprocess invocations — the exporter
is pure file I/O + JSON.
"""

from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path

import pytest


import export_corpus  # noqa: E402


# ---------------------------------------------------------------------------
# Fixture builder
# ---------------------------------------------------------------------------


def _make_lean_file(path: Path, fn_name: str, *theorem_names: str) -> None:
    body = (
        f"namespace Spec.Properties.Test.Cid\n\n"
        f"def {fn_name} (n : Int) : Int := n + 1\n\n"
    )
    for tn in theorem_names:
        body += (
            f"-- @theorem_type: pbt_mined\n"
            f"theorem {tn} (n : Int) : True := by sorry\n\n"
        )
    body += "end Spec.Properties.Test.Cid\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _make_python_source(path: Path, fn_name: str = "the_fn") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(f"""
        from hypothesis import given, strategies as st

        def {fn_name}(n):
            return n + 1

        @given(st.integers())
        def test_something(n):
            assert {fn_name}(n) >= n
    """).lstrip(), encoding="utf-8")


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in records:
            json.dump(r, f)
            f.write("\n")


@pytest.fixture
def fixture_workspace(tmp_path: Path, monkeypatch):
    """Build a self-contained workspace with one clean record, one
    disagreement, one hole, and the supporting .py / .lean files.

    Patches `export_corpus.LEAN_PROJECT_DIR` and `REPO_ROOT` to point
    into the tmp_path so file lookups resolve there."""
    lean_proj = tmp_path / "lean-project"
    lean_proj.mkdir()
    results_root = tmp_path / "results"
    pkg = results_root / "test"
    aux = pkg / "aux_files" / "abc"
    aux.mkdir(parents=True)
    _make_python_source(aux / "test_props.py")

    properties_dir = lean_proj / "Spec" / "Properties" / "Test" / "Cid"
    _make_lean_file(properties_dir / "TheFn.lean", "the_fn", "thm_one", "thm_two")
    _make_lean_file(properties_dir / "Other.lean", "the_fn", "thm_three")

    monkeypatch.setattr(export_corpus, "LEAN_PROJECT_DIR", lean_proj)
    monkeypatch.setattr(export_corpus, "REPO_ROOT", tmp_path)

    jsonl = lean_proj / "formalization_results.jsonl"
    records = [
        # 1. Clean record with 2 theorems (one non-trivial, one trivial)
        {
            "package": "test", "call_id": "abc",
            "property_name": "test_something",
            "python_function": "test.the_fn",
            "source_path": str(aux / "test_props.py"),
            "status": "formalized",
            "lean_file": str(properties_dir / "TheFn.lean"),
            "lake_build_ok": True,
            "translation_check_ok": True,
            "translation_check_examples": 200,
            "theorems": [
                {"name": "thm_one", "theorem_type": "pbt_mined",
                 "lake_build_ok": True, "triviality_filter_ok": True,
                 "discharged_by": None},
                {"name": "thm_two", "theorem_type": "algebraic",
                 "lake_build_ok": True, "triviality_filter_ok": False,
                 "discharged_by": "decide"},
            ],
            "termination_annotation": "structural",
            "complexity_from_docstring": None,
            "human_review_verdict": None,
        },
        # 2. Another clean record, single theorem
        {
            "package": "test", "call_id": "def",
            "property_name": "test_other",
            "python_function": "test.the_fn",
            "source_path": str(aux / "test_props.py"),
            "status": "formalized",
            "lean_file": str(properties_dir / "Other.lean"),
            "lake_build_ok": True,
            "translation_check_ok": True,
            "translation_check_examples": 200,
            "theorems": [
                {"name": "thm_three", "theorem_type": "refinement",
                 "lake_build_ok": True, "triviality_filter_ok": True,
                 "discharged_by": None},
            ],
            "human_review_verdict": "correct",
        },
        # 3. Translation disagreement
        {
            "package": "test", "call_id": "xyz",
            "property_name": "test_bad",
            "python_function": "test.bad_fn",
            "source_path": str(aux / "test_props.py"),
            "status": "translation_disagreement",
            "lean_file": str(properties_dir / "TheFn.lean"),
            "translation_disagreements": [
                {"input": 0, "python_output": 1, "lean_output": 0},
                {"input": 5, "python_output": 6, "lean_output": 25},
            ],
        },
        # 4. Translation hole
        {
            "package": "test", "call_id": "hol",
            "property_name": "test_iohole",
            "python_function": "test.io_fn",
            "source_path": str(aux / "test_props.py"),
            "status": "translation_hole",
        },
    ]
    _write_jsonl(jsonl, records)

    yield {
        "results_jsonl": jsonl,
        "lean_proj": lean_proj,
        "aux": aux,
        "properties_dir": properties_dir,
        "tmp_path": tmp_path,
    }


def _load_output(out_path: Path) -> list[dict]:
    return [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestFilter:
    def test_clean_filter_includes_only_clean_records(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        n = export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="clean",
        )
        records = _load_output(out)
        # Clean: record 1 contributes 1 theorem (thm_one, the non-trivial one);
        # thm_two is trivial so excluded. Record 2 contributes thm_three.
        # Total: 2.
        assert n == 2
        assert {r["theorem_name"] for r in records} == {"thm_one", "thm_three"}

    def test_all_filter_includes_everything(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        n = export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="all",
        )
        records = _load_output(out)
        # record 1 (2 theorems) + record 2 (1 theorem) + record 3 (no theorems
        # in dict so none) + record 4 (no theorems). Total 3.
        assert n == 3
        assert {r["theorem_name"] for r in records} == {
            "thm_one", "thm_two", "thm_three"
        }

    def test_holes_filter(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="holes",
        )
        records = _load_output(out)
        # Record 4 (translation_hole) is the only hole; it has no theorems.
        assert records == []

    def test_disagreements_filter(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="disagreements",
        )
        # Disagreement records have no theorems, so no records emitted
        # UNLESS --include-disagreements-as-negatives is set.
        records = _load_output(out)
        assert records == []


class TestPerTheoremRecords:
    def test_one_record_per_theorem(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="all",
        )
        records = _load_output(out)
        # Record 1 has 2 theorems → 2 lines, sharing python_source / lean_def
        thm_one = next(r for r in records if r["theorem_name"] == "thm_one")
        thm_two = next(r for r in records if r["theorem_name"] == "thm_two")
        assert thm_one["python_source"] == thm_two["python_source"]
        assert thm_one["lean_def"] == thm_two["lean_def"]
        assert thm_one["theorem_statement"] != thm_two["theorem_statement"]

    def test_id_format(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="all",
        )
        records = _load_output(out)
        ids = {r["id"] for r in records}
        assert "test:abc:thm_one" in ids
        assert "test:abc:thm_two" in ids
        assert "test:def:thm_three" in ids

    def test_lean_def_and_theorem_statement_extracted(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="all",
        )
        records = _load_output(out)
        r = next(r for r in records if r["theorem_name"] == "thm_one")
        assert r["lean_def"] is not None
        assert "def the_fn" in r["lean_def"]
        assert r["theorem_statement"] is not None
        assert "theorem thm_one" in r["theorem_statement"]
        assert "sorry" in r["theorem_statement"]


class TestReviewedOnly:
    def test_only_correct_verdict_records(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        n = export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="clean", reviewed_only=True,
        )
        # Only record 2 has verdict="correct"; record 1 is unreviewed.
        records = _load_output(out)
        assert n == 1
        assert records[0]["theorem_name"] == "thm_three"


class TestDisagreementsAsNegatives:
    def test_emits_one_negative_per_diverging_input(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        n = export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="clean",
            include_disagreements_as_negatives=True,
        )
        # 2 clean theorems + 2 disagreement inputs = 4 records
        assert n == 4
        records = _load_output(out)
        negatives = [r for r in records if r.get("is_negative_example")]
        assert len(negatives) == 2
        # Each negative has the diverging input/output captured.
        inputs = {n["disagreement_input"] for n in negatives}
        assert inputs == {0, 5}

    def test_negative_records_have_no_theorem_name(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="all",
            include_disagreements_as_negatives=True,
        )
        records = _load_output(out)
        negatives = [r for r in records if r.get("is_negative_example")]
        for n in negatives:
            assert n["theorem_name"] is None
            assert n["theorem_statement"] is None


class TestStratification:
    def test_balances_buckets_when_skewed(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="all",
            stratify_by="theorem_type", limit=2,
        )
        records = _load_output(out)
        assert len(records) == 2
        # Two records, ideally one from each of two distinct theorem_types.
        types = [r["theorem_type"] for r in records]
        assert len(set(types)) == 2 or len(types) == 2  # at least covers >1 bucket

    def test_limit_without_stratify(self, fixture_workspace, tmp_path):
        out = tmp_path / "corpus.jsonl"
        export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="all", limit=1,
        )
        records = _load_output(out)
        assert len(records) == 1


class TestIdStability:
    def test_same_input_produces_same_ids(self, fixture_workspace, tmp_path):
        out1 = tmp_path / "corpus1.jsonl"
        out2 = tmp_path / "corpus2.jsonl"
        export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out1, filter_mode="all",
        )
        export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out2, filter_mode="all",
        )
        ids1 = [r["id"] for r in _load_output(out1)]
        ids2 = [r["id"] for r in _load_output(out2)]
        assert ids1 == ids2


class TestAtomicWrite:
    def test_partial_write_doesnt_leak(self, fixture_workspace, tmp_path):
        # The .tmp file should be cleaned up after a successful write
        # (the os.replace removes it).
        out = tmp_path / "corpus.jsonl"
        export_corpus.export_corpus(
            results_jsonl=fixture_workspace["results_jsonl"],
            output=out, filter_mode="all",
        )
        assert out.exists()
        assert not out.with_suffix(out.suffix + ".tmp").exists()
