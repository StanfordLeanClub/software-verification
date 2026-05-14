#!/usr/bin/env python3
"""
CLI for human spot-review of formalised records.

Subcommands:
  sample  -- pick random unreviewed records, stratified by theorem_type
  show    -- display one formalisation (Python source, Lean def, theorems)
  mark    -- record a human verdict (correct / incorrect / partial)
  stats   -- print review-coverage and agreement-rate summaries

The review workflow exists to address hole B1 in the plan: theorem-
statement correctness has no automatic oracle, only mitigation via
sampling. After a corpus run, an operator reviews ~5% of clean records
and the resulting `human_review_verdict` field becomes the corpus
calibration metric reported alongside downstream model performance.

Stores verdicts via atomic in-place JSONL update: read everything,
modify the matching record, write to a sibling `.tmp` file, then
`os.replace`. Concurrent invocations on the same JSONL file are not
supported — review is interactive.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LEAN_PROJECT_DIR = REPO_ROOT / "lean-project"
DEFAULT_RESULTS_JSONL = LEAN_PROJECT_DIR / "formalization_results.jsonl"

VALID_VERDICTS = ("correct", "incorrect", "partial")


# ===========================================================================
# JSONL I/O
# ===========================================================================


def _read_records(path: Path) -> list[dict]:
    if not path.exists():
        sys.exit(f"Error: {path} does not exist.")
    out: list[dict] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            out.append(json.loads(line))
    return out


def _atomic_write(path: Path, records: list[dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for r in records:
            json.dump(r, f, default=str)
            f.write("\n")
    os.replace(tmp, path)


def _is_clean(record: dict) -> bool:
    """Same predicate as `export_corpus._is_clean` (kept inline here so
    this script has no import dependency on export_corpus)."""
    if record.get("status") != "formalized":
        return False
    if not record.get("lake_build_ok"):
        return False
    if not record.get("translation_check_ok"):
        return False
    for t in record.get("theorems") or []:
        if t.get("lake_build_ok") and t.get("triviality_filter_ok"):
            return True
    return False


# ===========================================================================
# sample
# ===========================================================================


def cmd_sample(args) -> None:
    records = _read_records(args.results_jsonl)
    pool = [r for r in records if _is_clean(r) and not r.get("human_reviewed")]
    if not pool:
        print("No unreviewed clean records.")
        return

    # Bucket by theorem_type — first theorem's type as a stand-in. Records
    # with multiple theorems are over-represented in the smallest bucket
    # by intent (each theorem contributes independently to that bucket).
    bucketed: dict[str, list[dict]] = defaultdict(list)
    for r in pool:
        for t in r.get("theorems") or []:
            if t.get("triviality_filter_ok"):
                bucketed[t.get("theorem_type", "unknown")].append(r)
                break
        else:
            bucketed["unknown"].append(r)

    # Round-robin pick across buckets to balance coverage.
    rng = random.Random(args.seed)
    for bucket_records in bucketed.values():
        rng.shuffle(bucket_records)

    buckets = [list(v) for v in bucketed.values()]
    picked: list[dict] = []
    seen_keys: set[tuple] = set()
    while len(picked) < args.n and any(buckets):
        for bucket in buckets:
            if not bucket:
                continue
            r = bucket.pop()
            key = (r.get("package"), r.get("call_id"), r.get("property_name"))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            picked.append(r)
            if len(picked) >= args.n:
                break
        buckets = [b for b in buckets if b]

    if not picked:
        print("Pool exhausted after dedup.")
        return

    for r in picked:
        ttype = "?"
        for t in r.get("theorems") or []:
            if t.get("triviality_filter_ok"):
                ttype = t.get("theorem_type", "unknown")
                break
        print(f"{r.get('package')}/{r.get('call_id')}/{r.get('property_name')}"
              f"  [bucket: {ttype}]")


# ===========================================================================
# show
# ===========================================================================


def cmd_show(args) -> None:
    records = _read_records(args.results_jsonl)
    # The user may pass either the property_name or the function name
    # (last segment of python_function). `python_function` can be
    # explicitly null in the JSONL, so guard the `.split` accordingly.
    matches = [
        r for r in records
        if r.get("call_id") == args.call_id
        and (
            r.get("property_name") == args.property_name
            or (r.get("python_function") or "").split(".")[-1] == args.property_name
        )
    ]
    if not matches:
        sys.exit(f"No record found for call_id={args.call_id} property={args.property_name}")
    record = matches[0]

    print(f"=== {record.get('package')}/{record.get('call_id')}/{record.get('property_name')} ===")
    print(f"Status:                  {record.get('status')}")
    print(f"Python function:         {record.get('python_function')}")
    print(f"Source path:             {record.get('source_path')}")
    print(f"Lake build ok:           {record.get('lake_build_ok')}")
    print(f"Translation check ok:    {record.get('translation_check_ok')}  "
          f"({record.get('translation_check_examples')} examples)")
    print(f"Termination:             {record.get('termination_annotation')}")
    print(f"Complexity (docstring):  {record.get('complexity_from_docstring')}")
    print(f"Suspected Python bug:    {record.get('suspected_python_bug_report')}")
    print(f"Existing review:         {record.get('human_review_verdict')}  "
          f"({record.get('human_review_notes')})")
    print()
    print("Theorems:")
    for t in record.get("theorems") or []:
        print(f"  - {t.get('name'):40} type={t.get('theorem_type'):12} "
              f"trivial_ok={t.get('triviality_filter_ok')} "
              f"discharged_by={t.get('discharged_by')}")
    print()

    # Print Python source and Lean def. Truncate long files to fit a
    # screen — reviewers should know the file paths to read more.
    src_path = record.get("source_path")
    lean_path = record.get("lean_file") or record.get("lean_file_absolute")
    if src_path:
        print(f"--- Python source: {src_path} ---")
        text = Path(src_path).read_text(encoding="utf-8", errors="replace") \
            if Path(src_path).exists() else "<not found>"
        for i, line in enumerate(text.splitlines()[:80], 1):
            print(f"{i:3}: {line}")
        if len(text.splitlines()) > 80:
            print(f"... ({len(text.splitlines()) - 80} more lines)")
        print()
    if lean_path:
        full = Path(lean_path)
        if not full.is_absolute():
            for candidate in (REPO_ROOT / lean_path, LEAN_PROJECT_DIR / lean_path):
                if candidate.exists():
                    full = candidate
                    break
        print(f"--- Lean file: {full} ---")
        if full.exists():
            text = full.read_text(encoding="utf-8", errors="replace")
            for i, line in enumerate(text.splitlines()[:120], 1):
                print(f"{i:3}: {line}")
            if len(text.splitlines()) > 120:
                print(f"... ({len(text.splitlines()) - 120} more lines)")
        else:
            print("<not found>")


# ===========================================================================
# mark
# ===========================================================================


def cmd_mark(args) -> None:
    if args.verdict not in VALID_VERDICTS:
        sys.exit(
            f"Verdict must be one of {VALID_VERDICTS}, got {args.verdict!r}"
        )
    records = _read_records(args.results_jsonl)
    updated = 0
    for r in records:
        if (
            r.get("call_id") == args.call_id
            and r.get("property_name") == args.property_name
        ):
            r["human_reviewed"] = True
            r["human_review_verdict"] = args.verdict
            r["human_review_notes"] = args.notes or ""
            updated += 1
    if updated == 0:
        sys.exit(
            f"No record found for call_id={args.call_id} "
            f"property_name={args.property_name}"
        )
    _atomic_write(args.results_jsonl, records)
    print(f"Updated {updated} record(s). Verdict: {args.verdict}")


# ===========================================================================
# stats
# ===========================================================================


def cmd_stats(args) -> None:
    records = _read_records(args.results_jsonl)
    total = len(records)
    clean = [r for r in records if _is_clean(r)]
    reviewed = [r for r in clean if r.get("human_reviewed")]
    verdicts = Counter(r.get("human_review_verdict") for r in reviewed)

    print(f"Total records:           {total}")
    print(f"Clean records:           {len(clean)}")
    print(f"Reviewed (clean only):   {len(reviewed)}  "
          f"({100 * len(reviewed) / len(clean) if clean else 0:.1f}%)")
    print()
    print("Verdicts:")
    for v in VALID_VERDICTS:
        print(f"  {v}:  {verdicts.get(v, 0)}")
    print()

    # Per-bucket agreement.
    per_bucket: dict[str, Counter] = defaultdict(Counter)
    for r in reviewed:
        ttype = "unknown"
        for t in r.get("theorems") or []:
            if t.get("triviality_filter_ok"):
                ttype = t.get("theorem_type", "unknown")
                break
        per_bucket[ttype][r.get("human_review_verdict")] += 1

    print("Per theorem_type:")
    for bucket, counts in sorted(per_bucket.items()):
        total_b = sum(counts.values())
        correct = counts.get("correct", 0)
        rate = 100 * correct / total_b if total_b else 0
        print(f"  {bucket:12}  reviewed={total_b}  agreement={rate:.0f}%  "
              f"({dict(counts)})")


# ===========================================================================
# Driver
# ===========================================================================


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--results-jsonl", type=Path, default=DEFAULT_RESULTS_JSONL,
        help=f"JSONL file to read/update (default: {DEFAULT_RESULTS_JSONL})",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("sample", help="Pick unreviewed records, stratified")
    sp.add_argument("--n", type=int, default=20)
    sp.add_argument("--seed", type=int, default=None)
    sp.set_defaults(func=cmd_sample)

    sp = sub.add_parser("show", help="Display one record")
    sp.add_argument("call_id")
    sp.add_argument("property_name")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("mark", help="Record a human verdict")
    sp.add_argument("call_id")
    sp.add_argument("property_name")
    sp.add_argument("--verdict", required=True, choices=VALID_VERDICTS)
    sp.add_argument("--notes", default="")
    sp.set_defaults(func=cmd_mark)

    sp = sub.add_parser("stats", help="Coverage and agreement-rate summary")
    sp.set_defaults(func=cmd_stats)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
