#!/usr/bin/env python3
"""
Post-processing pass: rigorous Python→Lean translation + theorem
proposal, with behavioural equivalence checked by a Hypothesis-driven
oracle.

For every property `/hypo` identified, this script dispatches a Claude
Code subprocess running `/formalize` that:

  1. Translates the Python function to a real Lean `def` (not axiom).
  2. Writes a `<Fn>_Runner.lean` JSON-IPC harness.
  3. Writes and runs a `translation_check_<fn>.py` oracle script that
     compares Python and Lean outputs on Hypothesis-generated inputs.
  4. Proposes theorems across the buckets pbt_mined / refinement /
     algebraic (with termination + complexity as metadata).
  5. Reports one of: FORMALIZED, TRANSLATION_HOLE,
     TRANSLATION_DISAGREEMENT, ALL_THEOREMS_HOLE.

This orchestrator then independently re-runs `lake build` on each
theorem, runs the triviality filter to flag auto-discharged theorems,
and records every outcome in `lean-project/formalization_results.jsonl`.

Failure handling: subprocess errors are recorded in the JSONL with the
relevant stdout/stderr tail. We do NOT wrap subprocess.run in
try/except to swallow errors — only specific known exceptions
(TimeoutExpired) are converted to structured results.

Usage:
    python orchestrators/formalize.py results/ [--max-workers N] [--model opus] [--package NAME]
    python orchestrators/formalize.py --regen-root         (regenerate Spec.lean imports only)
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LEAN_PROJECT_DIR = REPO_ROOT / "lean-project"
PROPERTIES_DIR = LEAN_PROJECT_DIR / "Spec" / "Properties"
RESULTS_JSONL = LEAN_PROJECT_DIR / "formalization_results.jsonl"
SPEC_ROOT_FILE = LEAN_PROJECT_DIR / "Spec.lean"
FORMALIZE_COMMAND = REPO_ROOT / "src" / "prompts" / "formalize.md"
MAX_WORKERS = 20

# Shared library modules live under lib/.
sys.path.insert(0, str(REPO_ROOT / "src" / "lib"))
import triviality_filter  # noqa: E402

progress_lock = threading.Lock()
write_lock = threading.Lock()
completed_count = 0
total_count = 0


# ===========================================================================
# Sanitisation and naming
# ===========================================================================


def sanitise_segment(name: str) -> str:
    """Sanitise a string to be a valid Lean namespace segment.

    Maps anything outside [A-Za-z0-9_] to underscore. A digit-leading
    segment gets an underscore prefix.
    """
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if cleaned and cleaned[0].isdigit():
        cleaned = "_" + cleaned
    return cleaned or "_"


def lean_namespace_for(package: str, call_id: str) -> str:
    """Build the Lean namespace path for a (package, call_id) pair."""
    pkg = sanitise_segment(package)
    cid = sanitise_segment(call_id)
    if pkg and pkg[0].islower():
        pkg = pkg[0].upper() + pkg[1:]
    if cid and cid[0].islower():
        cid = cid[0].upper() + cid[1:]
    return f"Spec.Properties.{pkg}.{cid}"


# ===========================================================================
# Property extraction from Python source
# ===========================================================================


def extract_given_properties(py_source: str) -> list[str]:
    """Return the names of top-level test functions decorated with @given.

    A function counts if any decorator is a `Call` whose function is
    named `given` (covering `@given(...)` and `@hypothesis.given(...)`).
    Hypothesis always requires `@given(...)` — a call, never a bare
    `@given` — so non-Call decorators are rejected.
    """
    tree = ast.parse(py_source)
    names: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call):
                continue
            target = dec.func
            if isinstance(target, ast.Name) and target.id == "given":
                names.append(node.name)
                break
            if isinstance(target, ast.Attribute) and target.attr == "given":
                names.append(node.name)
                break
    return names


def extract_given_properties_with_strategies(
    py_source: str,
) -> list[tuple[str, str]]:
    """Return `(name, strategy_source)` for each @given-decorated function.

    `strategy_source` is the Python source of the `@given(...)` call's
    argument list (joined by `, ` if multiple). The agent reuses this
    verbatim in the oracle script.

    The `name`s returned here are a subset of (or equal to)
    `extract_given_properties` — any function we can't recover the
    strategy source for is omitted (caller can fall back to the simpler
    function to know it exists at all).
    """
    tree = ast.parse(py_source)
    out: list[tuple[str, str]] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call):
                continue
            target = dec.func
            is_given = (
                (isinstance(target, ast.Name) and target.id == "given")
                or (isinstance(target, ast.Attribute) and target.attr == "given")
            )
            if not is_given:
                continue
            arg_sources = [ast.unparse(a) for a in dec.args]
            kwarg_sources = [
                f"{kw.arg}={ast.unparse(kw.value)}" for kw in dec.keywords
            ]
            strategy_source = ", ".join(arg_sources + kwarg_sources)
            out.append((node.name, strategy_source))
            break
    return out


_BUG_REPORT_PBT_RE = re.compile(
    r"##\s*Property-Based Test\s*\n+```python\n(.*?)\n```",
    re.DOTALL,
)


def extract_pbt_from_bug_report(md_text: str) -> str | None:
    """Pull the ```python block under ## Property-Based Test, or None."""
    match = _BUG_REPORT_PBT_RE.search(md_text)
    if not match:
        return None
    return match.group(1)


def infer_target_function(source_path: Path, property_name: str) -> str | None:
    """Best-effort: identify the Python function under test for a given
    `@given` property. Returns a dotted-path string (e.g.
    `requests.models.PreparedRequest.prepare_url`), or None if ambiguous.

    Heuristic: in the test function's body, find the first `Name` or
    `Attribute` `Call` whose root identifier was imported at the file
    level (via `import X` or `from M import X`). That's almost always
    the function under test.

    When ambiguous (no imports, multiple distinct calls, the call is
    `assert <something>` where the something is built locally), returns
    None and the caller falls back to handing the whole module to the
    agent.
    """
    try:
        tree = ast.parse(source_path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:
        return None

    # Build a set of imported names and their dotted-path origins.
    imported: dict[str, str] = {}  # local_name -> dotted_path
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                imported[local] = alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                local = alias.asname or alias.name
                imported[local] = f"{module}.{alias.name}" if module else alias.name

    # Find the test function.
    target_func = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name == property_name:
            target_func = node
            break
    if target_func is None:
        return None

    # Walk only the test body (not the decorator list, which would pick
    # up `@given(...)` as a Call and mis-identify `hypothesis.given` as
    # the function under test).
    candidates: list[str] = []
    for stmt in target_func.body:
        for sub in ast.walk(stmt):
            if not isinstance(sub, ast.Call):
                continue
            # Resolve the dotted-name root of the call.
            node = sub.func
            attrs: list[str] = []
            while isinstance(node, ast.Attribute):
                attrs.append(node.attr)
                node = node.value
            if isinstance(node, ast.Name):
                root = node.id
                if root in imported:
                    tail = ".".join(reversed(attrs))
                    full = f"{imported[root]}.{tail}" if tail else imported[root]
                    candidates.append(full)

    if not candidates:
        return None
    # If multiple distinct candidates, return the most common one
    # (often the function-under-test is called repeatedly within the
    # property body for setup + verification).
    from collections import Counter
    counts = Counter(candidates)
    most_common, _ = counts.most_common(1)[0]
    return most_common


# ===========================================================================
# Property enumeration over a results/ tree
# ===========================================================================


def enumerate_properties(results_dir: Path, package_filter: str | None):
    """Yield (package, call_id, source_path, property_name) tuples — at
    most once per (package, call_id, property_name) key.

    Sources, in priority order:
      1. results/<pkg>/aux_files/<call_id>/*.py — original test files
         the hypo agent left behind. Authoritative (full context).
         Skips `*.extracted.py` to avoid shadowing originals on re-runs.
      2. results/<pkg>/bug_reports/bug_report_*.md — PBT block extracted
         to a sibling `.extracted.py`, yielded only if the same
         (pkg, call_id, prop_name) wasn't already yielded from source 1.
    """
    if not results_dir.exists():
        sys.exit(f"Error: results dir {results_dir} does not exist")

    for pkg_dir in sorted(results_dir.iterdir()):
        if not pkg_dir.is_dir():
            continue
        if package_filter and pkg_dir.name != package_filter:
            continue

        seen: set[tuple[str, str, str]] = set()

        aux_root = pkg_dir / "aux_files"
        if aux_root.exists():
            for call_dir in sorted(aux_root.iterdir()):
                if not call_dir.is_dir():
                    continue
                for py_file in sorted(call_dir.glob("*.py")):
                    if py_file.name.endswith(".extracted.py"):
                        continue
                    source = py_file.read_text(encoding="utf-8", errors="replace")
                    for prop_name in extract_given_properties(source):
                        key = (pkg_dir.name, call_dir.name, prop_name)
                        if key in seen:
                            continue
                        seen.add(key)
                        yield (pkg_dir.name, call_dir.name, py_file, prop_name)

        bugs_root = pkg_dir / "bug_reports"
        if bugs_root.exists():
            for md_file in sorted(bugs_root.glob("bug_report_*.md")):
                md_text = md_file.read_text(encoding="utf-8", errors="replace")
                snippet = extract_pbt_from_bug_report(md_text)
                if snippet is None:
                    continue
                call_id = _call_id_for_bug_report(pkg_dir, md_file.name) \
                          or "from_bug_report"
                extracted_dir = pkg_dir / "aux_files" / call_id
                extracted_dir.mkdir(parents=True, exist_ok=True)
                extracted_path = extracted_dir / f"{md_file.stem}.extracted.py"
                if not extracted_path.exists():
                    extracted_path.write_text(snippet, encoding="utf-8")
                for prop_name in extract_given_properties(snippet):
                    key = (pkg_dir.name, call_id, prop_name)
                    if key in seen:
                        continue
                    seen.add(key)
                    yield (pkg_dir.name, call_id, extracted_path, prop_name)


def _call_id_for_bug_report(pkg_dir: Path, bug_report_name: str) -> str | None:
    """Look up the call_id that produced a given bug report via
    call_mappings.jsonl."""
    mappings = pkg_dir / "call_mappings.jsonl"
    if not mappings.exists():
        return None
    with mappings.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            if bug_report_name in record.get("bug_reports", []):
                return record.get("call_id")
    return None


# ===========================================================================
# JSONL completion tracking
# ===========================================================================


def get_completed_keys() -> set[tuple]:
    """Return (package, call_id, property_name) keys already processed."""
    if not RESULTS_JSONL.exists():
        return set()
    done: set[tuple] = set()
    with RESULTS_JSONL.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            key = (r.get("package"), r.get("call_id"), r.get("property_name"))
            done.add(key)
    return done


# ===========================================================================
# Markers and result parsing
# ===========================================================================


_MARKER_RE_CACHE: dict[str, re.Pattern] = {}

# The agent reports exactly one of these statuses on its final stdout
# line. `_find_marker` parses any of them; the orchestrator dispatches
# on which one appears.
MARKERS = (
    "FORMALIZED",
    "TRANSLATION_HOLE",
    "TRANSLATION_DISAGREEMENT",
    "ALL_THEOREMS_HOLE",
)


def _find_marker(text: str | None, marker: str) -> str | None:
    """Find lines like '<MARKER> <path>' in agent output. Line-anchored
    (modulo leading whitespace). Case-sensitive."""
    if not text:
        return None
    if marker not in _MARKER_RE_CACHE:
        _MARKER_RE_CACHE[marker] = re.compile(
            rf"^\s*{marker}\s+(\S.*)$", re.MULTILINE
        )
    match = _MARKER_RE_CACHE[marker].search(text)
    if match:
        return match.group(1).strip()
    return None


def find_any_marker(text: str | None) -> tuple[str | None, str | None]:
    """Return (marker, path) for the first matching status in `MARKERS`,
    or (None, None) if no marker found."""
    for marker in MARKERS:
        path = _find_marker(text, marker)
        if path:
            return (marker, path)
    return (None, None)


# ===========================================================================
# Theorem extraction from a generated Lean file
# ===========================================================================


# Matches:
#   -- @theorem_type: <bucket>
#   [optional doc comment / line comment / blank lines]
#   theorem <name>
#
# Captures (bucket, theorem_name). We deliberately allow Lean doc
# comments `/-- ... -/` and one-line `--` comments between the
# classification marker and the theorem declaration because that's
# natural Lean style — the agent often writes a docstring describing
# the theorem before the declaration itself. Blank lines are also OK.
#
# We use a lazy `[\s\S]*?` to span those intermediate lines, plus a
# negative-lookahead to make sure another `-- @theorem_type:` doesn't
# appear in the gap (which would belong to the next theorem, not this
# one).
_THEOREM_CLASSIFIED_RE = re.compile(
    r"^[ \t]*--[ \t]*@theorem_type:[ \t]*(\w+)[ \t]*$"            # marker line
    r"(?:\s*(?!--[ \t]*@theorem_type:)"                            # intervening lines:
    r"(?:/-[\s\S]*?-/|--[^\n]*|[ \t]*))*?"                         #   doc-comments / line-comments / blank lines
    r"\s*theorem[ \t]+(\w+)\b",                                    # the theorem itself
    re.MULTILINE,
)

VALID_THEOREM_TYPES = frozenset({"pbt_mined", "refinement", "algebraic"})


def extract_classified_theorems(lean_source: str) -> list[tuple[str, str]]:
    """Return [(theorem_type, theorem_name), ...] from a Lean file.

    Recognises the `-- @theorem_type: <bucket>` comment directly above
    a `theorem <name>` declaration. Theorems without a classification
    comment are NOT included — the agent prompt requires every theorem
    to carry one, and silent inclusion would muddy stratified sampling.
    """
    return [
        (m.group(1), m.group(2)) for m in _THEOREM_CLASSIFIED_RE.finditer(lean_source)
    ]


def normalise_theorem_type(raw: str) -> str:
    """Map a raw `@theorem_type:` value to one of the recognised buckets
    or `"unknown"`. The orchestrator records the normalised form in the
    JSONL so downstream filtering / stratification can be exact.

    A separate function (rather than inline in `formalize_one`) so the
    validation policy is independently testable.
    """
    return raw if raw in VALID_THEOREM_TYPES else "unknown"


# ===========================================================================
# Worker: formalize one property
# ===========================================================================


_slash_command_install_lock = threading.Lock()
_slash_command_installed_at: set[str] = set()


def _ensure_slash_command_available(cwd: Path) -> None:
    """Ensure `<cwd>/.claude/commands/formalize.md` exists. Idempotent
    and thread-safe (the actual copy happens at most once per process
    per cwd).

    Claude Code resolves `/formalize` by looking in `<cwd>/.claude/
    commands/formalize.md` (and `~/.claude/commands/`). Since our
    dispatch cwd is `lean-project/` (so the agent can invoke `lake
    build` directly), we install the slash command there. Mirrors
    `run.py:get_worker_dir`'s same trick for `hypo.md`.
    """
    key = str(cwd.resolve())
    with _slash_command_install_lock:
        if key in _slash_command_installed_at:
            return
        commands_dir = cwd / ".claude" / "commands"
        commands_dir.mkdir(parents=True, exist_ok=True)
        target = commands_dir / "formalize.md"
        shutil.copy(FORMALIZE_COMMAND, target)
        _slash_command_installed_at.add(key)


def append_result(record: dict) -> None:
    """Append a record to RESULTS_JSONL under a lock."""
    with write_lock:
        RESULTS_JSONL.parent.mkdir(parents=True, exist_ok=True)
        with RESULTS_JSONL.open("a", encoding="utf-8") as f:
            json.dump(record, f, default=str)
            f.write("\n")


# Bug-report filenames: `bug_report_<sanitised_target>_<YYYY-MM-DD_HH-MM>_<4hex>.md`
_BUG_REPORT_FILENAME_RE = re.compile(
    r"^bug_report_(?P<target>.+?)_"
    r"(?P<ts>\d{4}-\d{2}-\d{2}_\d{2}-\d{2})_"
    r"(?P<hash>[a-z0-9]{4})\.md$"
)


def _bug_report_target_from_filename(name: str) -> str | None:
    """Extract the sanitised-target portion of a bug-report filename.

    Returns the `<sanitised_target>` slice or None if the filename
    doesn't match the standard schema. Matching by target name (rather
    than full filename including timestamp + hash) is what makes dedup
    actually work across different agent invocations.
    """
    match = _BUG_REPORT_FILENAME_RE.match(name)
    return match.group("target") if match else None


def _existing_bug_report_targets(pkg_dir: Path) -> set[str]:
    """Return the set of sanitised-target strings for which a bug report
    already exists in `pkg_dir/bug_reports/`. Used to dedup surfaced
    bug reports against the /hypo pipeline's prior output.

    Dedup is intentionally coarse: matching by `<sanitised_target>`
    (i.e. the same Python function) catches the common case of two
    agents reporting the same bug. False negatives (under-dedup) are
    tolerable; false positives (over-dedup) would silently drop new
    bug reports, so coarse-but-conservative is the right policy.
    """
    bugs = pkg_dir / "bug_reports"
    out: set[str] = set()
    if not bugs.exists():
        return out
    for md in bugs.glob("bug_report_*.md"):
        target = _bug_report_target_from_filename(md.name)
        if target:
            out.add(target)
    return out


def _run_oracle_script(
    aux_files_dir: Path, fn_name: str
) -> tuple[int, str, str]:
    """Run translation_check_<fn>.py from aux_files_dir.

    Returns (returncode, stdout_tail, stderr_tail). Specific exit codes:
      0 -- agreement on all inputs
      1 -- disagreement (translation_disagreement_<fn>.md was written)
      2 -- non-JSON-serializable input domain (hole was written)
      3 -- Python non-determinism (hole was written)
    Other non-zero codes indicate script errors and propagate.

    Implementation note: we resolve the script path to absolute BEFORE
    invoking Python. Passing a relative path with `cwd=aux_files_dir`
    would cause Python to resolve the script path against the new cwd,
    doubling the directory prefix and producing a confusing "file not
    found" error with exit code 2 — which the orchestrator would
    mis-classify as the oracle's "non_json_input_domain" status.
    """
    script = (aux_files_dir / f"translation_check_{fn_name}.py").resolve()
    if not script.exists():
        return (-1, "", f"oracle script not found: {script}")

    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(aux_files_dir.resolve()),
        capture_output=True,
        text=True,
        timeout=600,
    )
    return (proc.returncode, proc.stdout[-2000:], proc.stderr[-2000:])


def _lake_build_module(module: str) -> tuple[int, str]:
    """Run `lake build <module>` from lean-project dir.
    Returns (returncode, stderr_tail)."""
    proc = subprocess.run(
        ["lake", "build", module],
        capture_output=True, text=True, timeout=600,
        cwd=str(LEAN_PROJECT_DIR),
    )
    return (proc.returncode, proc.stderr[-2000:])


def formalize_one(task: tuple, *, model: str, results_root: Path) -> dict:
    """Run `/formalize` on a single property, then independently verify
    everything the agent claimed.

    Phases (each contributes fields to the returned record):
      1. Dispatch the agent via `claude -p "/formalize ..."`.
      2. Parse the final marker (FORMALIZED / TRANSLATION_HOLE / ...).
      3. If FORMALIZED: independently run `lake build` on the module.
      4. If FORMALIZED: extract classified theorems from the .lean,
         then run triviality_filter per theorem.
      5. If FORMALIZED: independently run the oracle script.
      6. Collect surfaced bug reports; dedup against existing ones.
    """
    package, call_id, source_path, property_name = task

    pkg_dir = results_root / package
    aux_files_dir = pkg_dir / "aux_files" / call_id
    aux_files_dir.mkdir(parents=True, exist_ok=True)

    out_dir = PROPERTIES_DIR / sanitise_segment(package) / sanitise_segment(call_id)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Inference of the Python function under test happens orchestrator-
    # side, before the agent runs. The agent gets this as a hint.
    python_function = infer_target_function(source_path, property_name)

    # The canonical file-naming root used by BOTH the agent (when it
    # writes <Fn>.lean, <Fn>_Runner.lean, translation_check_<fn>.py)
    # and the orchestrator (when it independently runs lake build +
    # the oracle). Passing it explicitly avoids the agent and
    # orchestrator drifting on what "the function name" is.
    fn_root = sanitise_segment(
        python_function.split(".")[-1] if python_function else property_name
    )
    sanitised_fn_lower = fn_root  # for translation_check_<lower>.py
    # For Lean files we capitalise the first letter (namespace convention).
    sanitised_fn_lean = fn_root[:1].upper() + fn_root[1:] if fn_root else fn_root

    args_payload = {
        "source": str(source_path),
        "package": package,
        "call_id": call_id,
        "property_name": property_name,
        "python_function": python_function,
        "fn_name": fn_root,  # for translation_check_<fn_name>.py
        "lean_fn_name": sanitised_fn_lean,  # for <Fn>.lean and <Fn>_Runner.lean
        "out_dir": str(out_dir),
        "aux_files_dir": str(aux_files_dir),
        "lean_project_dir": str(LEAN_PROJECT_DIR),
    }

    record: dict = {
        "package": package,
        "call_id": call_id,
        "property_name": property_name,
        "python_function": python_function,
        "source_path": str(source_path),
        "started_at": datetime.now().isoformat(),
        "status": "agent_unclear",
        "lean_file": None,
        "lake_build_ok": None,
        "lake_stderr_tail": None,
        "translation_check_ok": None,
        "translation_check_examples": None,
        "translation_disagreements": None,
        "theorems": [],
        "termination_annotation": None,
        "complexity_from_docstring": None,
        "non_determinism_diverging_input": None,
        "non_json_sample_repr": None,
        "translation_hole_file": None,
        "suspected_python_bug_report": None,
        "duplicate_of_existing_bug": None,
        "human_reviewed": False,
        "human_review_verdict": None,
        "human_review_notes": None,
        "claude_cost_usd": None,
        "claude_duration_ms": None,
    }

    # --- Phase 1: dispatch agent ------------------------------------------------
    # Claude finds slash commands in `<cwd>/.claude/commands/<name>.md`
    # or `~/.claude/commands/<name>.md`. Since we cwd into LEAN_PROJECT_DIR
    # (so the agent can run `lake build` directly), we must ensure
    # `.claude/commands/formalize.md` exists there. mirrors run.py's
    # per-worker setup.
    _ensure_slash_command_available(LEAN_PROJECT_DIR)

    claude_path = shutil.which("claude") or "claude"
    proc = subprocess.run(
        [
            claude_path,
            "--output-format", "json",
            "-p", f"/formalize {json.dumps(args_payload)}",
            "--allowedTools",
                "Bash(lake:*)",
                "Bash(lean:*)",
                "Bash(python:*)",
                "Edit(*.lean)",
                "Write(*.lean)",
                "Edit(*.py)",
                "Write(*.py)",
                "Edit(*.md)",
                "Write(*.md)",
                "Read",
                "Todo",
            "--add-dir", str(LEAN_PROJECT_DIR),
            "--add-dir", str(source_path.parent),
            "--add-dir", str(aux_files_dir),
            "--permission-mode", "acceptEdits",
            "--model", model,
        ],
        capture_output=True,
        text=True,
        timeout=1800,
        cwd=str(LEAN_PROJECT_DIR),
    )
    record["returncode"] = proc.returncode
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

    # --- Phase 2: parse marker --------------------------------------------------
    marker, marker_path = find_any_marker(final_text)
    if marker is None:
        # Fallback: if the agent forgot to emit the marker but the
        # canonical artifacts exist at the expected paths, infer the
        # status from filesystem state. Without this, agents that
        # write markdown summaries instead of marker lines silently
        # drop into `agent_unclear` even though their work is fine.
        expected_lean = out_dir / f"{sanitised_fn_lean}.lean"
        expected_hole = out_dir / f"translation_hole_{sanitised_fn_lower}.md"
        expected_disagreement = (
            aux_files_dir / f"translation_disagreement_{sanitised_fn_lower}.md"
        )
        expected_theorem_holes = list(out_dir.glob(f"theorem_hole_{sanitised_fn_lower}_*.md"))
        if expected_lean.exists():
            marker = "FORMALIZED"
            marker_path = str(expected_lean.relative_to(LEAN_PROJECT_DIR))
            record["marker_inferred_from_filesystem"] = True
        elif expected_disagreement.exists():
            marker = "TRANSLATION_DISAGREEMENT"
            marker_path = str(expected_disagreement)
            record["marker_inferred_from_filesystem"] = True
        elif expected_hole.exists():
            marker = "TRANSLATION_HOLE"
            marker_path = str(expected_hole)
            record["marker_inferred_from_filesystem"] = True
        elif expected_theorem_holes:
            marker = "ALL_THEOREMS_HOLE"
            marker_path = str(expected_theorem_holes[0])
            record["marker_inferred_from_filesystem"] = True

    if marker == "FORMALIZED":
        record["status"] = "formalized"
        record["lean_file"] = marker_path
    elif marker == "TRANSLATION_HOLE":
        # Sub-classify the hole reason if we can read the file.
        record["translation_hole_file"] = marker_path
        record["status"] = _classify_translation_hole(marker_path)
    elif marker == "TRANSLATION_DISAGREEMENT":
        record["status"] = "translation_disagreement"
        record["translation_hole_file"] = marker_path  # disagreement md
    elif marker == "ALL_THEOREMS_HOLE":
        record["status"] = "all_theorems_hole"
        record["translation_hole_file"] = marker_path
    else:
        record["status"] = "agent_unclear"
        record["final_text_tail"] = (final_text or "")[-1000:]

    # --- Phase 3: independent lake build (only if FORMALIZED) ------------------
    if record["status"] == "formalized" and record["lean_file"]:
        # The agent reports a relative path; the file should live under
        # lean-project/. Resolve absolutely.
        lean_path_rel = record["lean_file"]
        # The marker can be either Spec/Properties/... (relative to lean-project)
        # or lean-project/Spec/Properties/... (relative to repo root). Try both.
        candidate1 = LEAN_PROJECT_DIR / lean_path_rel
        candidate2 = REPO_ROOT / lean_path_rel
        canonical_file = candidate1 if candidate1.exists() else candidate2
        record["lean_file_absolute"] = str(canonical_file) if canonical_file.exists() else None

        # Top-level module build first. Uses the same fn_name we passed
        # to the agent so naming is consistent end-to-end.
        ns = lean_namespace_for(package, call_id)
        module_top = f"{ns}.{sanitised_fn_lean}"
        build_rc, build_stderr = _lake_build_module(module_top)
        record["lake_build_ok"] = build_rc == 0
        record["lake_build_returncode"] = build_rc
        if build_rc != 0:
            record["lake_stderr_tail"] = build_stderr

        # --- Phase 4: triviality filter on each classified theorem -----------
        if canonical_file.exists() and build_rc == 0:
            lean_source = canonical_file.read_text(encoding="utf-8")
            record["termination_annotation"] = _parse_metadata_field(
                lean_source, "Termination", "strategy"
            )
            record["complexity_from_docstring"] = _parse_metadata_field(
                lean_source, "complexity_from_docstring"
            )

            theorems = extract_classified_theorems(lean_source)
            for ttype, tname in theorems:
                t_record = {
                    "name": tname,
                    "theorem_type": normalise_theorem_type(ttype),
                    "lake_build_ok": True,  # parent module built, so theorems built
                    "triviality_filter_ok": None,
                    "discharged_by": None,
                }
                tr = triviality_filter.is_trivially_discharged(
                    LEAN_PROJECT_DIR, canonical_file, tname, module_top
                )
                t_record["triviality_filter_ok"] = not tr.is_trivial
                t_record["discharged_by"] = tr.discharged_by
                record["theorems"].append(t_record)

        # --- Phase 5: independent oracle re-run ------------------------------
        # The agent already ran the oracle to decide its status; we
        # re-run it independently. This catches the case where the
        # agent's script was flawed (or, more interestingly, where the
        # agent claimed FORMALIZED without actually running the oracle).
        # Uses the same fn_name we passed to the agent.
        oracle_rc, oracle_stdout, oracle_stderr = _run_oracle_script(
            aux_files_dir, sanitised_fn_lower
        )
        record["translation_check_returncode"] = oracle_rc
        # Status codes 1/2/3 are the oracle's documented exits. We
        # cross-check the expected artifact actually exists on disk —
        # otherwise the script may have crashed on a Python-level
        # argument error (also exit 2) that we'd misinterpret.
        disagreement_md = aux_files_dir / f"translation_disagreement_{sanitised_fn_lower}.md"
        hole_md = aux_files_dir / f"translation_hole_{sanitised_fn_lower}.md"
        if oracle_rc == 0:
            record["translation_check_ok"] = True
        elif oracle_rc == 1 and disagreement_md.exists():
            record["translation_check_ok"] = False
            record["status"] = "translation_disagreement"
            record["translation_hole_file"] = str(disagreement_md)
        elif oracle_rc == 2 and hole_md.exists():
            record["translation_check_ok"] = False
            record["status"] = "non_json_input_domain"
            record["translation_hole_file"] = str(hole_md)
        elif oracle_rc == 3 and hole_md.exists():
            record["translation_check_ok"] = False
            record["status"] = "python_non_deterministic"
            record["translation_hole_file"] = str(hole_md)
        elif oracle_rc == -1:
            # Script not found — agent didn't write it. This is a real
            # protocol violation; record it but don't crash the worker.
            record["translation_check_ok"] = False
            record["oracle_missing"] = True
            record["claude_stderr_tail"] = oracle_stderr
        else:
            # Exit codes 1/2/3 WITHOUT the corresponding hole file =
            # the script crashed for a non-oracle reason (Python
            # argument error, import failure, etc.). Don't pretend
            # this is a documented oracle outcome.
            record["translation_check_ok"] = False
            record["oracle_unexpected_exit"] = oracle_rc
            record["oracle_stderr_tail"] = oracle_stderr
            record["oracle_stdout_tail"] = oracle_stdout

    # --- Phase 6: surfaced bug-report dedup ------------------------------------
    # Look for any bug_report_*.md the agent wrote into aux_files_dir
    # (the formalize.md prompt instructs them to write there).
    #
    # Dedup against existing reports in pkg_dir/bug_reports/ matches on
    # the sanitised-target portion of the filename, NOT the full stem
    # (which includes timestamp + random hash and never matches across
    # invocations). See `_bug_report_target_from_filename`.
    surfaced = sorted(aux_files_dir.glob("bug_report_*.md"))
    if surfaced:
        existing_targets = _existing_bug_report_targets(pkg_dir)
        for bug in surfaced:
            this_target = _bug_report_target_from_filename(bug.name)
            if this_target and this_target in existing_targets:
                record["duplicate_of_existing_bug"] = this_target
                # Don't promote dup to top-level bug_reports.
            else:
                # Move into the canonical bug_reports/ tree.
                bug_reports_dir = pkg_dir / "bug_reports"
                bug_reports_dir.mkdir(exist_ok=True)
                target_path = bug_reports_dir / bug.name
                if not target_path.exists():
                    shutil.move(str(bug), str(target_path))
                    record["suspected_python_bug_report"] = str(target_path)
                    if this_target:
                        existing_targets.add(this_target)

    return record


# ===========================================================================
# Parsing leading-comment metadata blocks
# ===========================================================================


def _parse_metadata_field(
    lean_source: str, header: str, subkey: str | None = None
) -> str | None:
    """Parse a metadata line from the file's leading `/- ... -/` comment.

    For top-level fields like `complexity_from_docstring: "O(n log n)"`,
    pass `header="complexity_from_docstring"` and `subkey=None`.

    For nested fields like `Termination:\n  strategy: structural`, pass
    `header="Termination"` and `subkey="strategy"`. Returns the field
    value (stripped of quotes) or None if not found.
    """
    if subkey is None:
        # Top-level: header: value
        pattern = re.compile(
            rf"^[ \t]*{re.escape(header)}:[ \t]*(.+?)[ \t]*$", re.MULTILINE
        )
    else:
        # Nested: under `header:` block, indented `subkey: value`
        pattern = re.compile(
            rf"^[ \t]*{re.escape(header)}:.*?\n(?:[ \t]*[A-Za-z_]+:.*?\n)*?"
            rf"[ \t]+{re.escape(subkey)}:[ \t]*(.+?)[ \t]*$",
            re.MULTILINE | re.DOTALL,
        )
    match = pattern.search(lean_source)
    if not match:
        return None
    value = match.group(1).strip()
    # Strip wrapping quotes if any.
    if (value.startswith('"') and value.endswith('"')) \
            or (value.startswith("'") and value.endswith("'")):
        value = value[1:-1]
    if value.lower() == "null":
        return None
    return value or None


# Translation-hole reason → status mapping. Used when we read the hole
# file to classify the kind of hole.
_HOLE_REASON_TO_STATUS = {
    "io": "translation_hole",
    "mutation": "translation_hole",
    "opaque_type": "translation_hole",
    "dynamic_type": "translation_hole",
    "non_json_input_domain": "non_json_input_domain",
    "python_non_deterministic": "python_non_deterministic",
    "strategy_no_refinement": "translation_hole",
    "python_internals": "translation_hole",
    "runner_construction": "translation_hole",
    "other": "translation_hole",
}


def _classify_translation_hole(hole_path: str | None) -> str:
    """Read the **Reason**: line of a translation_hole_*.md and map it
    to a JSONL status. Defaults to `translation_hole` if unparseable."""
    if not hole_path:
        return "translation_hole"
    # The agent writes paths either relative to repo root or absolute.
    candidates = [Path(hole_path), REPO_ROOT / hole_path, LEAN_PROJECT_DIR / hole_path]
    for p in candidates:
        if p.exists():
            text = p.read_text(encoding="utf-8", errors="replace")
            match = re.search(
                r"\*\*Reason\*\*:\s*(\w+)", text
            )
            if match:
                reason = match.group(1).strip().lower()
                return _HOLE_REASON_TO_STATUS.get(reason, "translation_hole")
            return "translation_hole"
    return "translation_hole"


# ===========================================================================
# Spec.lean regeneration
# ===========================================================================


def regenerate_spec_root() -> int:
    """Rewrite the import block in Spec.lean to include every property
    `.lean` file under Spec/Properties/. Returns the number of imports.
    """
    if not SPEC_ROOT_FILE.exists():
        return 0
    text = SPEC_ROOT_FILE.read_text(encoding="utf-8")

    imports = []
    # Walk both the Python-pipeline output (Spec/Properties/) and the
    # C-pipeline output (Spec/CProperties/) so a single sentinel block
    # holds every per-function module.
    for search_dir in (PROPERTIES_DIR, LEAN_PROJECT_DIR / "Spec" / "CProperties"):
        if not search_dir.exists():
            continue
        for lean_file in sorted(search_dir.rglob("*.lean")):
            # Don't include Runner files in the root — they have main()
            # and aren't theorem-bearing modules.
            if lean_file.stem.endswith("_Runner"):
                continue
            rel = lean_file.relative_to(LEAN_PROJECT_DIR).with_suffix("")
            imports.append(f"import {'.'.join(rel.parts)}")

    new_block = "\n".join(imports)
    pattern = re.compile(
        r"-- IMPORTS_BEGIN\n.*?-- IMPORTS_END",
        re.DOTALL,
    )
    if not pattern.search(text):
        sys.exit("Error: Spec.lean is missing IMPORTS_BEGIN/IMPORTS_END markers.")
    replacement = (
        "-- IMPORTS_BEGIN\n"
        + new_block
        + ("\n" if new_block else "")
        + "-- IMPORTS_END"
    )
    new_text = pattern.sub(replacement, text)
    SPEC_ROOT_FILE.write_text(new_text, encoding="utf-8")
    return len(imports)


# ===========================================================================
# Driver
# ===========================================================================


def _bump_progress() -> str:
    global completed_count
    with progress_lock:
        completed_count += 1
        return f"[{completed_count}/{total_count}]"


def _run_task(task: tuple, model: str, results_root: Path) -> dict:
    package, call_id, _src, prop_name = task
    record = formalize_one(task, model=model, results_root=results_root)
    append_result(record)
    progress = _bump_progress()
    status = record.get("status", "?")
    extra = ""
    if status == "formalized":
        n_theorems = len(record.get("theorems") or [])
        n_clean = sum(
            1 for t in (record.get("theorems") or [])
            if t.get("triviality_filter_ok")
        )
        check_ok = record.get("translation_check_ok")
        extra = f" lake_ok={record.get('lake_build_ok')} oracle_ok={check_ok} theorems={n_clean}/{n_theorems}_clean"
    print(f"[{progress}] {package}/{call_id}/{prop_name}: {status}{extra}")
    return record


def _print_summary() -> None:
    """Read RESULTS_JSONL and print stratified counts."""
    if not RESULTS_JSONL.exists():
        return
    counts = {
        "formalized": 0, "translation_hole": 0, "translation_disagreement": 0,
        "non_json_input_domain": 0, "python_non_deterministic": 0,
        "all_theorems_hole": 0, "agent_unclear": 0,
    }
    clean_count = 0
    trivial_only = 0
    suspected_bugs = 0
    bucket_counts = {"pbt_mined": 0, "refinement": 0, "algebraic": 0}
    complexity_count = 0

    with RESULTS_JSONL.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            status = r.get("status", "agent_unclear")
            counts[status] = counts.get(status, 0) + 1

            theorems = r.get("theorems") or []
            any_clean_theorem = any(
                t.get("triviality_filter_ok") and t.get("lake_build_ok")
                for t in theorems
            )
            is_clean = (
                status == "formalized"
                and r.get("lake_build_ok")
                and r.get("translation_check_ok")
                and any_clean_theorem
            )
            if is_clean:
                clean_count += 1
                for t in theorems:
                    if t.get("triviality_filter_ok") and t.get("lake_build_ok"):
                        bucket = t.get("theorem_type", "unknown")
                        bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1
            elif status == "formalized" and theorems and not any_clean_theorem:
                trivial_only += 1
            if r.get("suspected_python_bug_report"):
                suspected_bugs += 1
            if r.get("complexity_from_docstring"):
                complexity_count += 1

    print("\n=== Summary ===")
    print(f"Formalized clean:           {clean_count}  "
          f"(lake_build_ok && check_ok && some non-trivial theorem)")
    print(f"Translation disagreements:  {counts['translation_disagreement']}")
    print(f"Translation holes:          {counts['translation_hole']}  "
          f"(Python feature not translatable)")
    print(f"Non-JSON input domains:     {counts['non_json_input_domain']}  "
          f"(strategy generates non-serializable inputs)")
    print(f"Non-deterministic Python:   {counts['python_non_deterministic']}  "
          f"(Python disagrees with itself)")
    print(f"All-theorems holes:         {counts['all_theorems_hole']}  "
          f"(translation succeeded but no theorem built)")
    print(f"Trivial-only theorems:      {trivial_only}")
    print(f"Suspected Python bugs:      {suspected_bugs}")
    print(f"Agent unclear:              {counts['agent_unclear']}")
    print("\nTheorem buckets (clean only):")
    for bucket in ("pbt_mined", "refinement", "algebraic"):
        print(f"  {bucket}: {bucket_counts.get(bucket, 0)}")
    print(f"\nComplexity from docstring:  {complexity_count}  "
          f"(metadata-only annotations)")
    print(f"\nFull results: {RESULTS_JSONL}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results_dir", type=Path, nargs="?",
                        help="Path to the results/ tree produced by run.py")
    parser.add_argument("--max-workers", type=int, default=MAX_WORKERS)
    parser.add_argument("--model", choices=["opus", "sonnet", "haiku"],
                        default="opus")
    parser.add_argument("--package", default=None,
                        help="Restrict to one package directory")
    parser.add_argument("--property", default=None,
                        help="Restrict to one property name (exact match)")
    parser.add_argument("--limit", type=int, default=None,
                        help="Stop after N properties (useful for smoke tests)")
    parser.add_argument("--regen-root", action="store_true",
                        help="Regenerate Spec.lean's import block and exit")
    args = parser.parse_args()

    if args.regen_root:
        n = regenerate_spec_root()
        print(f"Regenerated Spec.lean with {n} imports.")
        return

    if args.results_dir is None:
        parser.error("results_dir is required unless --regen-root is given")

    if shutil.which("claude") is None:
        sys.exit("Error: `claude` CLI not found in PATH.")
    if shutil.which("lake") is None:
        sys.exit("Error: `lake` not found in PATH. Run utils/setup_lean.py first.")

    done = get_completed_keys()
    tasks = []
    for t in enumerate_properties(args.results_dir, args.package):
        key = (t[0], t[1], t[3])
        if key in done:
            continue
        if args.property and t[3] != args.property:
            continue
        tasks.append(t)
        if args.limit is not None and len(tasks) >= args.limit:
            break

    global total_count
    total_count = len(tasks)
    if total_count == 0:
        print("Nothing to do — all properties already formalised (or none found).")
        regenerate_spec_root()
        _print_summary()
        return

    print(f"Formalising {total_count} properties with {args.max_workers} workers "
          f"(model={args.model})")

    results_root = args.results_dir
    with ThreadPoolExecutor(max_workers=args.max_workers) as ex:
        futures = [ex.submit(_run_task, t, args.model, results_root) for t in tasks]
        for fut in futures:
            fut.result()

    n_imports = regenerate_spec_root()
    print(f"\nSpec.lean now imports {n_imports} property module(s).")
    _print_summary()


if __name__ == "__main__":
    main()
