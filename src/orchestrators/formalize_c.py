#!/usr/bin/env python3
"""Stage 2 orchestrator for the C pipeline.

For every (library, fn_name) target in the manifest, this script:
  1. Runs `bash build.sh` to ensure the C runner binary is current.
  2. Dispatches /formalize_c which writes:
       Spec/CProperties/<lib>/<call_id>/<Fn>.lean
       Spec/CProperties/<lib>/<call_id>/<Fn>_Runner.lean
       c-harnesses/<lib>/<call_id>/translation_check_<fn>.py
  3. Independently re-runs `lake build`, triviality filter, and the
     differential oracle.
  4. Appends one record per target to c_formalization_results.jsonl.

Sister of formalize.py. Most internal helpers are imported directly from
formalize (sanitisation, marker parsing, theorem extraction, triviality
filter, oracle runner, lake builder, bug-report dedup, metadata parser,
spec-root regeneration) — the C variants only diverge where the C side
is genuinely different (manifest-driven enumeration, build-script
invocation, C-specific hole-reason status enum).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

# Shared infrastructure from the Python pipeline.
import formalize as _f  # noqa: E402
import triviality_filter  # noqa: E402


REPO_ROOT = _f.REPO_ROOT
LEAN_PROJECT_DIR = _f.LEAN_PROJECT_DIR
C_PROPERTIES_DIR = LEAN_PROJECT_DIR / "Spec" / "CProperties"
C_HARNESSES_DIR = REPO_ROOT / "output" / "c-harnesses"
RESULTS_JSONL = LEAN_PROJECT_DIR / "c_formalization_results.jsonl"
FORMALIZE_C_COMMAND = REPO_ROOT / "src" / "prompts" / "formalize_c.md"
DEFAULT_MANIFEST = REPO_ROOT / "inputs" / "c-targets" / "manifest.json"
MAX_WORKERS = 4
DISPATCH_TIMEOUT = 1800

C_PROPERTIES_DIR.mkdir(parents=True, exist_ok=True)

progress_lock = threading.Lock()
write_lock = threading.Lock()
completed_count = 0
total_count = 0

# C-specific hole-reason -> JSONL status. Mirrors _f._HOLE_REASON_TO_STATUS
# but with C-specific reasons.
_C_HOLE_REASON_TO_STATUS = {
    "c_io": "translation_hole",
    "c_mutation": "translation_hole",
    "c_opaque_type": "translation_hole",
    "ub_in_strategy_domain": "ub_in_strategy_domain",
    "strategy_no_refinement": "translation_hole",
    "runner_construction": "translation_hole",
    "c_non_deterministic": "c_non_deterministic",
    "other": "translation_hole",
}


@dataclass(frozen=True)
class Target:
    library: str
    fn_name: str
    source_path: Path
    include_dirs: tuple[Path, ...]
    extra_cflags: str
    call_id: str

    @property
    def harness_dir(self) -> Path:
        return C_HARNESSES_DIR / self.library / self.call_id

    @property
    def out_dir(self) -> Path:
        return C_PROPERTIES_DIR / self.library / self.call_id

    @property
    def lean_fn_name(self) -> str:
        s = _f.sanitise_segment(self.fn_name)
        return s[:1].upper() + s[1:] if s else s

    @property
    def runner_binary(self) -> Path:
        return self.harness_dir / f"{self.fn_name}_runner"


def derive_call_id(library: str, fn_name: str) -> str:
    return hashlib.sha256(f"{library}:{fn_name}:v1".encode()).hexdigest()[:8]


def load_manifest(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def enumerate_targets(manifest: dict) -> Iterable[Target]:
    for library, entry in manifest.items():
        source_dir = Path(entry["source_dir"])
        include_dirs = tuple(Path(d) for d in entry.get("include_dirs", []))
        extra_cflags = entry.get("extra_cflags", "")
        for fn in entry["functions"]:
            yield Target(
                library=library,
                fn_name=fn["name"],
                source_path=source_dir / fn["file"],
                include_dirs=include_dirs,
                extra_cflags=extra_cflags,
                call_id=derive_call_id(library, fn["name"]),
            )


def get_completed_keys() -> set[tuple[str, str, str]]:
    """(library, call_id, fn_name) tuples already recorded as formalized.

    The C-side dedup key — mirrors formalize.get_completed_keys but reads
    the C JSONL and uses fn_name in place of property_name.
    """
    if not RESULTS_JSONL.exists():
        return set()
    done: set[tuple[str, str, str]] = set()
    for line in RESULTS_JSONL.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        key = (r.get("library"), r.get("call_id"), r.get("fn_name"))
        if all(key):
            done.add(key)
    return done


def append_result(record: dict) -> None:
    with write_lock:
        RESULTS_JSONL.parent.mkdir(parents=True, exist_ok=True)
        with RESULTS_JSONL.open("a", encoding="utf-8") as f:
            json.dump(record, f, default=str)
            f.write("\n")


def _invoke_build(harness_dir: Path) -> tuple[int, str]:
    """Run build.sh from harness_dir. Returns (returncode, stderr_tail)."""
    script = harness_dir / "build.sh"
    if not script.exists():
        return (-1, f"build.sh missing at {script}")
    proc = subprocess.run(
        ["bash", str(script)],
        capture_output=True, text=True, timeout=180,
        cwd=str(harness_dir),
    )
    return (proc.returncode, proc.stderr[-2000:])


def _classify_c_translation_hole(hole_path: str | None) -> str:
    """Read **Reason**: from translation_hole_*.md, map to JSONL status."""
    if not hole_path:
        return "translation_hole"
    for p in [Path(hole_path), REPO_ROOT / hole_path, LEAN_PROJECT_DIR / hole_path]:
        if p.exists():
            text = p.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"\*\*Reason\*\*:\s*(\w+)", text)
            if m:
                return _C_HOLE_REASON_TO_STATUS.get(m.group(1).strip().lower(), "translation_hole")
    return "translation_hole"


def _lean_namespace_for_c(library: str, call_id: str) -> str:
    """C-pipeline namespace: Spec.CProperties.<library>.<call_id>.

    Sister of _f.lean_namespace_for which produces Spec.Properties.<Pkg>.<CallId>.
    """
    lib = _f.sanitise_segment(library)
    cid = _f.sanitise_segment(call_id)
    if lib and lib[0].islower():
        lib = lib[0].upper() + lib[1:]
    if cid and cid[0].islower():
        cid = cid[0].upper() + cid[1:]
    return f"Spec.CProperties.{lib}.{cid}"


def _dispatch_formalize_c(target: Target, model: str) -> tuple[subprocess.CompletedProcess, dict]:
    """Dispatch /formalize_c against `target`. Returns (proc, payload).

    payload is the JSON args dict — kept for record-keeping.
    """
    _f._ensure_slash_command_available_alias = None  # noqa: F841 — silence linters
    # Install /formalize_c command into LEAN_PROJECT_DIR/.claude/commands/
    commands_dir = LEAN_PROJECT_DIR / ".claude" / "commands"
    target_cmd = commands_dir / "formalize_c.md"
    if not target_cmd.exists():
        commands_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(FORMALIZE_C_COMMAND, target_cmd)

    target.out_dir.mkdir(parents=True, exist_ok=True)
    target.harness_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "library": target.library,
        "fn_name": target.fn_name,
        "c_function": target.fn_name,
        "call_id": target.call_id,
        "c_source_path": str(target.source_path),
        "c_runner_binary": str(target.runner_binary),
        "lean_fn_name": target.lean_fn_name,
        "out_dir": str(target.out_dir),
        "c_harness_dir": str(target.harness_dir),
        "lean_project_dir": str(LEAN_PROJECT_DIR),
    }

    claude = shutil.which("claude") or "claude"
    proc = subprocess.run(
        [
            claude,
            "--output-format", "json",
            "-p", f"/formalize_c {json.dumps(payload)}",
            "--allowedTools",
            "Bash(lake:*)", "Bash(lean:*)", "Bash(python:*)",
            "Bash(bash:*)",
            "Edit(*.lean)", "Write(*.lean)",
            "Edit(*.py)", "Write(*.py)",
            "Edit(*.md)", "Write(*.md)",
            "Read", "Todo",
            "--add-dir", str(LEAN_PROJECT_DIR),
            "--add-dir", str(target.source_path.parent),
            "--add-dir", str(target.harness_dir),
            "--add-dir", str(REPO_ROOT),
            "--permission-mode", "acceptEdits",
            "--model", model,
        ],
        capture_output=True, text=True, timeout=DISPATCH_TIMEOUT,
        cwd=str(LEAN_PROJECT_DIR),
    )
    return proc, payload


def formalize_one_c(target: Target, model: str) -> dict:
    """Run /formalize_c on one target, then independently verify."""
    record: dict = {
        "library": target.library,
        "call_id": target.call_id,
        "fn_name": target.fn_name,
        "c_function": target.fn_name,
        "c_source_path": str(target.source_path),
        "started_at": datetime.now().isoformat(),
        "status": "agent_unclear",
        "lean_file": None,
        "lake_build_ok": None,
        "lake_stderr_tail": None,
        "translation_check_ok": None,
        "translation_check_returncode": None,
        "theorems": [],
        "termination_annotation": None,
        "complexity_from_docstring": None,
        "ub_constraints": None,
        "fixed_width_choice": None,
        "translation_hole_file": None,
        "suspected_bug_report": None,
        "duplicate_of_existing_bug": None,
        "human_reviewed": False,
        "human_review_verdict": None,
        "human_review_notes": None,
        "claude_cost_usd": None,
        "claude_duration_ms": None,
    }

    # Phase 0: build the C runner (pre-dispatch). If build fails, never call agent.
    build_rc, build_err = _invoke_build(target.harness_dir)
    record["build_returncode"] = build_rc
    if build_rc != 0 or not target.runner_binary.exists():
        record["status"] = "build_failure"
        record["build_stderr_tail"] = build_err
        record["finished_at"] = datetime.now().isoformat()
        return record

    # Phase 1: dispatch agent.
    try:
        proc, _payload = _dispatch_formalize_c(target, model)
        record["returncode"] = proc.returncode
    except subprocess.TimeoutExpired as e:
        record["status"] = "agent_unclear"
        record["claude_stderr_tail"] = f"timeout after {e.timeout}s"
        record["finished_at"] = datetime.now().isoformat()
        return record
    record["finished_at"] = datetime.now().isoformat()

    parsed = None
    if proc.stdout:
        try:
            parsed = json.loads(proc.stdout)
        except json.JSONDecodeError:
            parsed = None
    if parsed is not None:
        record["claude_cost_usd"] = parsed.get("total_cost_usd")
        record["claude_duration_ms"] = parsed.get("duration_api_ms")
        final_text = parsed.get("result", "") or ""
    else:
        record["claude_stdout_tail"] = (proc.stdout or "")[-2000:]
        record["claude_stderr_tail"] = (proc.stderr or "")[-2000:]
        final_text = ""

    # Phase 2: parse marker.
    marker, marker_path = _f.find_any_marker(final_text)
    if marker is None:
        # Filesystem fallback (same idea as formalize_one).
        lean_path = target.out_dir / f"{target.lean_fn_name}.lean"
        hole_md = target.harness_dir / f"translation_hole_{target.fn_name}.md"
        disagreement_md = target.harness_dir / f"translation_disagreement_{target.fn_name}.md"
        theorem_holes = list(target.out_dir.glob(f"theorem_hole_{target.fn_name}_*.md"))
        if lean_path.exists():
            marker, marker_path = "FORMALIZED", str(lean_path.relative_to(LEAN_PROJECT_DIR))
            record["marker_inferred_from_filesystem"] = True
        elif disagreement_md.exists():
            marker, marker_path = "TRANSLATION_DISAGREEMENT", str(disagreement_md)
            record["marker_inferred_from_filesystem"] = True
        elif hole_md.exists():
            marker, marker_path = "TRANSLATION_HOLE", str(hole_md)
            record["marker_inferred_from_filesystem"] = True
        elif theorem_holes:
            marker, marker_path = "ALL_THEOREMS_HOLE", str(theorem_holes[0])
            record["marker_inferred_from_filesystem"] = True

    if marker == "FORMALIZED":
        record["status"] = "formalized"
        record["lean_file"] = marker_path
    elif marker == "TRANSLATION_HOLE":
        record["translation_hole_file"] = marker_path
        record["status"] = _classify_c_translation_hole(marker_path)
    elif marker == "TRANSLATION_DISAGREEMENT":
        record["status"] = "translation_disagreement"
        record["translation_hole_file"] = marker_path
    elif marker == "ALL_THEOREMS_HOLE":
        record["status"] = "all_theorems_hole"
        record["translation_hole_file"] = marker_path
    else:
        record["final_text_tail"] = (final_text or "")[-1000:]

    # Phase 3: independent lake build (only if FORMALIZED).
    if record["status"] == "formalized" and record["lean_file"]:
        candidate1 = LEAN_PROJECT_DIR / record["lean_file"]
        candidate2 = REPO_ROOT / record["lean_file"]
        canonical = candidate1 if candidate1.exists() else candidate2
        record["lean_file_absolute"] = str(canonical) if canonical.exists() else None

        ns = _lean_namespace_for_c(target.library, target.call_id)
        module_top = f"{ns}.{target.lean_fn_name}"
        build_rc, build_stderr = _f._lake_build_module(module_top)
        record["lake_build_ok"] = build_rc == 0
        record["lake_build_returncode"] = build_rc
        if build_rc != 0:
            record["lake_stderr_tail"] = build_stderr

        # Phase 4: extract metadata + triviality filter.
        if canonical.exists() and build_rc == 0:
            lean_source = canonical.read_text(encoding="utf-8")
            record["termination_annotation"] = _f._parse_metadata_field(
                lean_source, "Termination", "strategy")
            record["complexity_from_docstring"] = _f._parse_metadata_field(
                lean_source, "complexity_from_docstring")
            record["ub_constraints"] = _f._parse_metadata_field(
                lean_source, "UB constraints honored")
            record["fixed_width_choice"] = _f._parse_metadata_field(
                lean_source, "fixed_width_choice")

            for ttype, tname in _f.extract_classified_theorems(lean_source):
                t_record = {
                    "name": tname,
                    "theorem_type": _f.normalise_theorem_type(ttype),
                    "lake_build_ok": True,
                    "triviality_filter_ok": None,
                    "discharged_by": None,
                }
                tr = triviality_filter.is_trivially_discharged(
                    LEAN_PROJECT_DIR, canonical, tname, module_top)
                t_record["triviality_filter_ok"] = not tr.is_trivial
                t_record["discharged_by"] = tr.discharged_by
                record["theorems"].append(t_record)

        # Phase 5: independent oracle re-run.
        oracle_rc, oracle_stdout, oracle_stderr = _f._run_oracle_script(
            target.harness_dir, target.fn_name)
        record["translation_check_returncode"] = oracle_rc
        disagreement_md = target.harness_dir / f"translation_disagreement_{target.fn_name}.md"
        hole_md = target.harness_dir / f"translation_hole_{target.fn_name}.md"
        if oracle_rc == 0:
            record["translation_check_ok"] = True
        elif oracle_rc == 1 and disagreement_md.exists():
            record["translation_check_ok"] = False
            record["status"] = "translation_disagreement"
            record["translation_hole_file"] = str(disagreement_md)
        elif oracle_rc == 3 and hole_md.exists():
            record["translation_check_ok"] = False
            record["status"] = "c_non_deterministic"
            record["translation_hole_file"] = str(hole_md)
        elif oracle_rc == -1:
            record["translation_check_ok"] = False
            record["oracle_missing"] = True
            record["oracle_stderr_tail"] = oracle_stderr
        else:
            record["translation_check_ok"] = False
            record["oracle_unexpected_exit"] = oracle_rc
            record["oracle_stderr_tail"] = oracle_stderr
            record["oracle_stdout_tail"] = oracle_stdout

    # Phase 6: surfaced bug reports — dedup against c-harnesses/<lib>/bug_reports/.
    lib_bug_dir = C_HARNESSES_DIR / target.library / "bug_reports"
    surfaced = sorted(target.harness_dir.glob("bug_report_*.md"))
    if surfaced:
        existing = _f._existing_bug_report_targets(C_HARNESSES_DIR / target.library)
        for bug in surfaced:
            target_name = _f._bug_report_target_from_filename(bug.name)
            if target_name and target_name in existing:
                record["duplicate_of_existing_bug"] = target_name
            else:
                lib_bug_dir.mkdir(parents=True, exist_ok=True)
                dst = lib_bug_dir / bug.name
                if not dst.exists():
                    shutil.move(str(bug), str(dst))
                    record["suspected_bug_report"] = str(dst)
                    if target_name:
                        existing.add(target_name)

    return record


def _run_task(target: Target, model: str) -> dict:
    record = formalize_one_c(target, model)
    append_result(record)
    global completed_count
    with progress_lock:
        completed_count += 1
        progress = f"[{completed_count}/{total_count}]"
    status = record.get("status", "?")
    extra = ""
    if status == "formalized":
        n_thm = len(record.get("theorems") or [])
        n_clean = sum(1 for t in (record.get("theorems") or [])
                      if t.get("triviality_filter_ok"))
        extra = (f" lake_ok={record.get('lake_build_ok')} "
                 f"oracle_ok={record.get('translation_check_ok')} "
                 f"theorems={n_clean}/{n_thm}_clean")
    print(f"{progress} {target.library}/{target.fn_name}: {status}{extra}")
    return record


def _print_summary() -> None:
    if not RESULTS_JSONL.exists():
        return
    counts = {
        "formalized": 0, "translation_hole": 0, "translation_disagreement": 0,
        "c_non_deterministic": 0, "ub_in_strategy_domain": 0,
        "all_theorems_hole": 0, "agent_unclear": 0, "build_failure": 0,
    }
    clean = 0
    bucket = {"pbt_mined": 0, "refinement": 0, "algebraic": 0}
    for line in RESULTS_JSONL.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        s = r.get("status", "agent_unclear")
        counts[s] = counts.get(s, 0) + 1
        theorems = r.get("theorems") or []
        any_clean = any(t.get("triviality_filter_ok") and t.get("lake_build_ok")
                        for t in theorems)
        if (s == "formalized" and r.get("lake_build_ok") and
                r.get("translation_check_ok") and any_clean):
            clean += 1
            for t in theorems:
                if t.get("triviality_filter_ok") and t.get("lake_build_ok"):
                    bucket[t.get("theorem_type", "unknown")] = bucket.get(
                        t.get("theorem_type", "unknown"), 0) + 1

    print("\n=== Summary (C pipeline) ===")
    print(f"Formalized clean:           {clean}")
    print(f"Translation disagreements:  {counts['translation_disagreement']}")
    print(f"Translation holes:          {counts['translation_hole']}")
    print(f"UB-in-strategy holes:       {counts['ub_in_strategy_domain']}")
    print(f"C non-deterministic:        {counts['c_non_deterministic']}")
    print(f"All-theorems holes:         {counts['all_theorems_hole']}")
    print(f"Build failures:             {counts['build_failure']}")
    print(f"Agent unclear:              {counts['agent_unclear']}")
    print("\nTheorem buckets (clean only):")
    for b in ("pbt_mined", "refinement", "algebraic"):
        print(f"  {b}: {bucket.get(b, 0)}")
    print(f"\nFull results: {RESULTS_JSONL}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("manifest", nargs="?", default=str(DEFAULT_MANIFEST), type=Path)
    p.add_argument("--library", help="Filter to one library")
    p.add_argument("--fn", help="Filter to one function")
    p.add_argument("--max-workers", type=int, default=MAX_WORKERS)
    p.add_argument("--model", choices=["opus", "sonnet", "haiku"], default="opus")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--regen-root", action="store_true",
                   help="Regenerate Spec.lean and exit")
    p.add_argument("--summary-only", action="store_true",
                   help="Print summary of c_formalization_results.jsonl and exit")
    args = p.parse_args()

    if args.regen_root:
        n = _f.regenerate_spec_root()
        print(f"Regenerated Spec.lean with {n} imports.")
        return 0
    if args.summary_only:
        _print_summary()
        return 0

    if shutil.which("claude") is None:
        sys.exit("Error: `claude` CLI not found in PATH.")
    if shutil.which("lake") is None:
        sys.exit("Error: `lake` not found in PATH.")

    manifest = load_manifest(args.manifest)
    targets = list(enumerate_targets(manifest))
    if args.library:
        targets = [t for t in targets if t.library == args.library]
    if args.fn:
        targets = [t for t in targets if t.fn_name == args.fn]

    done = get_completed_keys()
    todo = [t for t in targets
            if (t.library, t.call_id, t.fn_name) not in done]
    if args.limit:
        todo = todo[:args.limit]

    if len(targets) > len(todo):
        print(f"Skipping {len(targets) - len(todo)} already-formalized targets")
    if not todo:
        print("Nothing to do.")
        _f.regenerate_spec_root()
        _print_summary()
        return 0

    global total_count
    total_count = len(todo)
    print(f"Formalizing {total_count} target(s) with {args.max_workers} worker(s) "
          f"(model={args.model})")

    with ThreadPoolExecutor(max_workers=args.max_workers) as ex:
        futs = [ex.submit(_run_task, t, args.model) for t in todo]
        for f in futs:
            f.result()

    n = _f.regenerate_spec_root()
    print(f"\nSpec.lean now imports {n} module(s).")
    _print_summary()
    return 0


if __name__ == "__main__":
    sys.exit(main())
