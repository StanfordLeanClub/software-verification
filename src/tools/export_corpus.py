#!/usr/bin/env python3
"""
Flatten `lean-project/formalization_results.jsonl` + the referenced
Lean / Python files into a single self-contained training corpus.

This is the bridge between "we have a structured artifact tree" and
"we have a JSONL the next project can train on without traversing two
filesystem trees." The output is one self-contained JSON object per
theorem, with `python_source`, `lean_def`, and `theorem_statement`
embedded directly.

Pure file I/O + JSON. Does NOT require Lake to be installed. Can be run
on a machine that only has the artifact tree.

Usage:
    python tools/export_corpus.py --output corpus_v1.jsonl
    python tools/export_corpus.py --output corpus_v1.jsonl --filter all
    python tools/export_corpus.py --output corpus_v1.jsonl \\
        --include-disagreements-as-negatives \\
        --stratify-by theorem_type --limit 5000
    python tools/export_corpus.py --output corpus_v1.jsonl --reviewed-only
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterator

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LEAN_PROJECT_DIR = REPO_ROOT / "lean-project"
DEFAULT_RESULTS_JSONL = LEAN_PROJECT_DIR / "formalization_results.jsonl"


# ===========================================================================
# Filter predicates
# ===========================================================================


def _has_clean_theorem(record: dict) -> bool:
    """A record contributes to the clean corpus iff at least one of its
    theorems built AND survived the triviality filter."""
    for t in record.get("theorems") or []:
        if t.get("lake_build_ok") and t.get("triviality_filter_ok"):
            return True
    return False


def _is_clean(record: dict) -> bool:
    """The canonical "clean" predicate used by downstream consumers."""
    return (
        record.get("status") == "formalized"
        and bool(record.get("lake_build_ok"))
        and bool(record.get("translation_check_ok"))
        and _has_clean_theorem(record)
    )


def _filter_record(record: dict, filter_mode: str) -> bool:
    """Return True iff `record` matches `filter_mode`."""
    status = record.get("status")
    if filter_mode == "clean":
        return _is_clean(record)
    if filter_mode == "all":
        return True
    if filter_mode == "formalized":
        return status == "formalized"
    if filter_mode == "holes":
        return status in {
            "translation_hole",
            "non_json_input_domain",
            "python_non_deterministic",
            "all_theorems_hole",
        }
    if filter_mode == "disagreements":
        return status == "translation_disagreement"
    raise ValueError(f"unknown filter mode: {filter_mode}")


# ===========================================================================
# Extracting source slices from the on-disk Lean files
# ===========================================================================


def _read_file(path_str: str | None) -> str | None:
    if not path_str:
        return None
    candidates = [Path(path_str), REPO_ROOT / path_str, LEAN_PROJECT_DIR / path_str]
    for p in candidates:
        if p.exists():
            return p.read_text(encoding="utf-8", errors="replace")
    return None


# A `theorem <name> ... := by sorry` block, captured as a single string.
# The match starts at the `theorem` keyword and ends at the first newline
# after the proof. Comments after `sorry` are included in the captured
# string (they're part of the canonical statement).
def _theorem_statement(lean_source: str, theorem_name: str) -> str | None:
    pattern = re.compile(
        rf"(theorem\s+{re.escape(theorem_name)}\b.*?:=\s*by\s+sorry[^\n]*)",
        re.DOTALL,
    )
    match = pattern.search(lean_source)
    return match.group(1) if match else None


# A `def <name> ... := <body>` block. We capture from `def` through the
# end of the body — heuristically, until the next blank line or another
# top-level declaration. This is approximate; for cleaner extraction the
# agent could be asked to mark def boundaries, but the heuristic suffices
# for training data.
def _def_block(lean_source: str, def_name: str | None = None) -> str | None:
    if def_name:
        pattern = re.compile(
            rf"(def\s+{re.escape(def_name)}\b[\s\S]*?)(?=\n\s*(?:theorem|def|axiom|namespace|end)\b|\Z)",
            re.MULTILINE,
        )
    else:
        # First def in the file.
        pattern = re.compile(
            r"(def\s+\w[\s\S]*?)(?=\n\s*(?:theorem|def|axiom|namespace|end)\b|\Z)",
            re.MULTILINE,
        )
    match = pattern.search(lean_source)
    return match.group(1).rstrip() if match else None


def _python_function_source(
    source_path: str, fn_name: str | None
) -> str | None:
    """Extract the source of `fn_name` (e.g. "loads" from "json.loads")
    from `source_path` via AST. Returns the def's source slice, or
    `None` if extraction fails for any reason: missing source, no
    `fn_name` hint, malformed Python, or function not found in the file.

    Returning None on failure (rather than falling back to the whole
    file) is deliberate: a partial / wrong / over-broad embedded
    `python_source` would silently degrade training data. Consumers
    that want the raw source can read `source_path` separately.

    Note: `source_path` is typically the Hypothesis TEST file, which
    imports the function under test from elsewhere. So even when the
    AST parses successfully, the function under test usually isn't
    in this file and we correctly return None.
    """
    if not source_path or not fn_name:
        return None
    text = _read_file(source_path)
    if not text:
        return None
    last = fn_name.split(".")[-1]
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name == last:
            lines = text.splitlines()
            start = node.lineno - 1
            end = node.end_lineno if node.end_lineno else start + 1
            return "\n".join(lines[start:end])
    return None


# ===========================================================================
# Record building
# ===========================================================================


def _build_corpus_records(
    formalization_record: dict,
    *,
    include_source: bool,
    include_lean_def: bool,
    include_runner: bool,
    drop_trivial: bool = False,
) -> Iterator[dict]:
    """Yield one corpus record per surviving theorem of the input.

    When `drop_trivial=True`, theorems that the triviality filter
    flagged (auto-discharged by decide/trivial/rfl/etc.) are skipped.
    This is the default for the `clean` filter mode, which is what
    most training pipelines consume.
    """
    pkg = formalization_record.get("package")
    call_id = formalization_record.get("call_id")
    python_fn = formalization_record.get("python_function")
    lean_file_path = formalization_record.get("lean_file") \
        or formalization_record.get("lean_file_absolute")
    lean_source = _read_file(lean_file_path) if lean_file_path else None
    python_source = (
        _python_function_source(
            formalization_record.get("source_path"), python_fn
        )
        if include_source else None
    )
    lean_def = _def_block(lean_source) if (lean_source and include_lean_def) else None

    runner_source = None
    if include_runner and lean_file_path:
        runner_path = Path(lean_file_path).parent / (
            Path(lean_file_path).stem + "_Runner.lean"
        )
        runner_source = _read_file(str(runner_path))

    for theorem in formalization_record.get("theorems") or []:
        if drop_trivial and not theorem.get("triviality_filter_ok"):
            continue
        tname = theorem.get("name")
        record = {
            "id": f"{pkg}:{call_id}:{tname}",
            "package": pkg,
            "call_id": call_id,
            "python_function": python_fn,
            "python_source": python_source,
            "lean_def": lean_def,
            "lean_runner": runner_source,
            "theorem_name": tname,
            "theorem_type": theorem.get("theorem_type"),
            "theorem_statement": (
                _theorem_statement(lean_source, tname) if lean_source else None
            ),
            "translation_check_ok": formalization_record.get("translation_check_ok"),
            "translation_check_examples": formalization_record.get(
                "translation_check_examples"
            ),
            "termination_annotation": formalization_record.get(
                "termination_annotation"
            ),
            "complexity_from_docstring": formalization_record.get(
                "complexity_from_docstring"
            ),
            "triviality_filter_ok": theorem.get("triviality_filter_ok"),
            "discharged_by": theorem.get("discharged_by"),
            "human_review_verdict": formalization_record.get("human_review_verdict"),
            "is_negative_example": False,
        }
        yield record


def _build_negative_records(
    formalization_record: dict, *, include_source: bool
) -> Iterator[dict]:
    """For a `translation_disagreement` record, yield one negative
    record per diverging input. These exist as training-time negatives
    (the Lean def disagrees with Python — instructive for a discriminator
    or for fine-tuning to avoid known bad translations)."""
    diffs = formalization_record.get("translation_disagreements") or []
    pkg = formalization_record.get("package")
    call_id = formalization_record.get("call_id")
    python_fn = formalization_record.get("python_function")
    lean_file_path = formalization_record.get("lean_file") \
        or formalization_record.get("lean_file_absolute")
    lean_source = _read_file(lean_file_path) if lean_file_path else None
    python_source = (
        _python_function_source(
            formalization_record.get("source_path"), python_fn
        )
        if include_source else None
    )
    lean_def = _def_block(lean_source) if lean_source else None

    for i, diff in enumerate(diffs):
        record = {
            "id": f"{pkg}:{call_id}:disagreement_{i}",
            "package": pkg,
            "call_id": call_id,
            "python_function": python_fn,
            "python_source": python_source,
            "lean_def": lean_def,
            "is_negative_example": True,
            "disagreement_input": diff.get("input") if isinstance(diff, dict) else diff,
            "python_output": diff.get("python_output") if isinstance(diff, dict) else None,
            "lean_output": diff.get("lean_output") if isinstance(diff, dict) else None,
            "theorem_name": None,
            "theorem_type": None,
            "theorem_statement": None,
        }
        yield record


# ===========================================================================
# Stratified sampling
# ===========================================================================


def _stratified_subset(
    records: list[dict], field: str, limit: int
) -> list[dict]:
    """Take up to `limit` records, balanced across distinct values of
    `field`. Uses per-bucket caps with round-robin pulls so the smallest
    bucket dictates fairness."""
    if limit <= 0 or not records:
        return []
    bucketed: dict[Any, list[dict]] = defaultdict(list)
    for r in records:
        bucketed[r.get(field)].append(r)
    buckets = list(bucketed.values())
    out: list[dict] = []
    while len(out) < limit and any(buckets):
        for bucket in buckets:
            if not bucket:
                continue
            out.append(bucket.pop(0))
            if len(out) >= limit:
                break
        buckets = [b for b in buckets if b]
    return out


# ===========================================================================
# Driver
# ===========================================================================


def export_corpus(
    *,
    results_jsonl: Path,
    output: Path,
    filter_mode: str = "clean",
    include_source: bool = True,
    include_lean_def: bool = True,
    include_runner: bool = False,
    include_disagreements_as_negatives: bool = False,
    stratify_by: str | None = None,
    limit: int | None = None,
    reviewed_only: bool = False,
) -> int:
    """Export the corpus. Returns the number of records written."""
    if not results_jsonl.exists():
        sys.exit(f"Error: {results_jsonl} does not exist.")

    all_records: list[dict] = []
    with results_jsonl.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                src = json.loads(line)
            except json.JSONDecodeError as e:
                sys.exit(f"Error: invalid JSONL line: {e}\n  {line[:200]}")

            # Reviewed-only is layered on top of the filter so a record
            # must pass BOTH gates.
            if reviewed_only and src.get("human_review_verdict") != "correct":
                continue

            if _filter_record(src, filter_mode):
                all_records.extend(_build_corpus_records(
                    src,
                    include_source=include_source,
                    include_lean_def=include_lean_def,
                    include_runner=include_runner,
                    # In clean mode, drop trivial theorems (the consumer
                    # expects a non-trivial training corpus). Other
                    # modes preserve all theorems with their flags so
                    # downstream analysis can see the failure breakdown.
                    drop_trivial=(filter_mode == "clean"),
                ))

            if include_disagreements_as_negatives \
                    and src.get("status") == "translation_disagreement":
                all_records.extend(_build_negative_records(
                    src, include_source=include_source,
                ))

    if stratify_by and limit is not None:
        all_records = _stratified_subset(all_records, stratify_by, limit)
    elif limit is not None:
        all_records = all_records[:limit]

    # Atomic write: write to a sibling .tmp, then os.replace.
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_suffix(output.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for r in all_records:
            json.dump(r, f, default=str)
            f.write("\n")
    os.replace(tmp, output)
    return len(all_records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True,
                        help="Destination JSONL path")
    parser.add_argument(
        "--results-jsonl", type=Path, default=DEFAULT_RESULTS_JSONL,
        help=f"Source JSONL (default: {DEFAULT_RESULTS_JSONL})",
    )
    parser.add_argument(
        "--filter",
        choices=["clean", "all", "formalized", "holes", "disagreements"],
        default="clean",
    )
    parser.add_argument("--no-source", action="store_true",
                        help="Omit the Python source from each record")
    parser.add_argument("--no-lean-def", action="store_true",
                        help="Omit the Lean def from each record")
    parser.add_argument("--include-runner", action="store_true",
                        help="Include the Lean runner source")
    parser.add_argument("--include-disagreements-as-negatives", action="store_true",
                        help="Emit one negative record per diverging input")
    parser.add_argument("--stratify-by",
                        choices=["theorem_type", "package", "termination_annotation"],
                        help="Balance output across distinct values of FIELD")
    parser.add_argument("--limit", type=int, help="Max records to emit")
    parser.add_argument("--reviewed-only", action="store_true",
                        help="Only export records with human_review_verdict == 'correct'")
    args = parser.parse_args()

    n = export_corpus(
        results_jsonl=args.results_jsonl,
        output=args.output,
        filter_mode=args.filter,
        include_source=not args.no_source,
        include_lean_def=not args.no_lean_def,
        include_runner=args.include_runner,
        include_disagreements_as_negatives=args.include_disagreements_as_negatives,
        stratify_by=args.stratify_by,
        limit=args.limit,
        reviewed_only=args.reviewed_only,
    )
    print(f"Exported {n} records to {args.output}")


if __name__ == "__main__":
    main()
