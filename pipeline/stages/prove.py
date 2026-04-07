"""Proving loop: iterate LLM fixes until Lean checks and no sorry or budget exceeded."""

from __future__ import annotations

import json
import re
from pathlib import Path

from pipeline.config import AppConfig
from pipeline.harnesses.lean import run_lean_harness
from pipeline.lean_tool import LEAN_CHECK_SCHEMA, make_lean_check_handler
from pipeline.llm_parse import (
    GENERATED_THEOREMS_MARKER,
    merge_prove_lean_response,
    strip_thinking_spans,
    theorem_proof_stats,
)
from pipeline.model_client import ModelClient
from pipeline.prompts.prove import prove_prompt
from pipeline.types import ProveIterationResult, ProveResult

_THEOREM_START = re.compile(r"(?m)^[ \t]*(theorem|lemma)\s+")
_ERROR_LINE = re.compile(r"^.*?:(\d+):\d+: error:", re.MULTILINE)


def _has_sorry(lean_text: str) -> bool:
    return bool(re.search(r"\bsorry\b", lean_text))


def _extract_failing_theorems(module: str, stderr: str) -> str | None:
    """Return a focused string describing only failing theorem declarations + their errors.

    Parses error line numbers from ``stderr``, maps them to the theorem/lemma
    declaration that contains each line, and returns the declarations + the
    specific error lines.  Returns ``None`` if parsing yields nothing useful
    (fall back to the full module dump).
    """
    if not stderr.strip():
        return None

    lines = module.splitlines()
    n = len(lines)

    # Collect 1-based line numbers that have errors in the theorem section.
    marker_line = next(
        (i + 1 for i, ln in enumerate(lines) if GENERATED_THEOREMS_MARKER in ln),
        0,
    )

    error_linenos: list[int] = []
    for m in _ERROR_LINE.finditer(stderr):
        lineno = int(m.group(1))
        if lineno >= marker_line:
            error_linenos.append(lineno)

    if not error_linenos:
        return None

    # Find theorem declaration start lines (1-based) in the theorem section.
    decl_starts: list[int] = []
    for i, ln in enumerate(lines):
        if i + 1 < marker_line:
            continue
        if _THEOREM_START.match(ln):
            decl_starts.append(i + 1)  # 1-based

    if not decl_starts:
        return None

    # For each error line, find which theorem block it belongs to.
    failing_decl_starts: set[int] = set()
    for err_line in error_linenos:
        # The theorem that contains err_line is the last decl_start ≤ err_line.
        owner = None
        for ds in decl_starts:
            if ds <= err_line:
                owner = ds
        if owner is not None:
            failing_decl_starts.add(owner)

    if not failing_decl_starts:
        return None

    # Build the focused output: declaration text + relevant error lines.
    parts: list[str] = []
    sorted_starts = sorted(failing_decl_starts)
    for start in sorted_starts:
        # Declaration ends just before the next theorem starts (or end of file).
        next_starts = [ds for ds in decl_starts if ds > start]
        end = (next_starts[0] - 1) if next_starts else n
        decl_text = "\n".join(lines[start - 1 : end]).strip()

        # Gather error lines that belong to this declaration.
        if next_starts:
            next_decl = next_starts[0]
        else:
            next_decl = n + 1
        relevant_errors = [
            line
            for line in stderr.splitlines()
            if (m := _ERROR_LINE.match(line)) and start <= int(m.group(1)) < next_decl
        ]
        parts.append(f"-- theorem/lemma (lines {start}–{end}):\n{decl_text}")
        if relevant_errors:
            parts.append("-- errors:\n" + "\n".join(relevant_errors))

    return "\n\n".join(parts) if parts else None


def run_prove_loop(
    *,
    prove_client: ModelClient,
    config: AppConfig,
    initial_module: str,
    run_dir: Path,
    lean_file: Path,
) -> ProveResult:
    """Single long tool-calling conversation that proves all theorems.

    Instead of outer rounds that discard intra-round progress, we run one
    conversation with a large tool budget. A commit message is injected every
    ``commit_interval`` tool calls to force the model to emit a fenced patch,
    which is merged into the module immediately via a lean_check wrapper that
    also triggers a merge. Progress (which theorems are still sorry) is tracked
    and injected after each commit so the model never re-derives what it already
    knows.
    """
    module = initial_module.strip()
    total_tool_budget = config.limits.max_prove_iterations * config.limits.max_prove_tool_calls
    commit_interval = config.limits.max_prove_tool_calls  # commit every N tool calls
    history: list[ProveIterationResult] = []

    prove_scratch = run_dir / "prove_tool_scratch.lean"

    # We intercept lean_check calls to (a) run Lean and (b) opportunistically
    # merge any complete theorem the model sends through the tool.
    base_handler = make_lean_check_handler(config, prove_scratch)
    merge_count = 0

    def lean_check_and_merge(args_json: str) -> str:
        nonlocal module, merge_count
        result = base_handler(args_json)

        # Try to merge whatever the model sent into the live module.
        try:
            args = json.loads(args_json)
            snippet = args.get("code", "")
        except Exception:
            snippet = ""

        if snippet and ("```lean" in snippet or "theorem" in snippet or "lemma" in snippet):
            candidate = snippet if snippet.startswith("import") else snippet
            merged = merge_prove_lean_response(module, candidate).strip()
            if merged != module:
                module = merged
                merge_count += 1
                snap = run_dir / f"prove_check_{merge_count:02d}.lean"
                snap.write_text(module, encoding="utf-8")

        return result

    # Build the initial sorry summary to orient the model.
    sorry_names = _sorry_theorem_names(module)
    commit_msg = _build_commit_message(sorry_names)

    messages = prove_prompt(
        lean_module=module,
        compiler_stdout="",
        compiler_stderr="",
        iteration=0,
        failing_theorems=None,
        sorry_names=sorry_names,
    )

    raw = prove_client.complete_with_tools(
        messages,
        tools=[LEAN_CHECK_SCHEMA],
        tool_handlers={"lean_check": lean_check_and_merge},
        stage="prove",
        max_tool_rounds=total_tool_budget,
        commit_interval=commit_interval,
        commit_message=commit_msg,
    )

    (run_dir / "stage_prove_raw.txt").write_text(raw, encoding="utf-8")

    if "```lean" not in raw and "```lean4" not in raw:
        (run_dir / "stage_prove_no_fence.txt").write_text(
            "WARNING: prove stage produced no fenced Lean block.", encoding="utf-8"
        )

    # Final merge from the last fenced block in the raw response.
    for_merge = strip_thinking_spans(raw)
    module = merge_prove_lean_response(module, for_merge).strip()

    # Final Lean check.
    lean_file.write_text(module, encoding="utf-8")
    harness = run_lean_harness(config=config, module_text=module, lean_file=lean_file)
    sorry_left = _has_sorry(module)
    theorems_total, theorems_proved = theorem_proof_stats(module)
    compiler_messages = f"{harness.stdout}\n{harness.stderr}".strip()
    history.append(
        ProveIterationResult(
            iteration=0,
            lean_module=module,
            harness_success=harness.success,
            sorry_remaining=sorry_left,
            compiler_messages=compiler_messages,
        )
    )

    full_success = harness.success and not sorry_left
    if full_success:
        err: str | None = None
    else:
        parts: list[str] = []
        if not harness.success:
            parts.append("Lean check failed")
        if sorry_left:
            parts.append("stub sorry remains in at least one theorem")
        err = "; ".join(parts) if parts else "Prove stage incomplete."

    (run_dir / "stage_prove_proof_stats.txt").write_text(
        f"theorems_without_stub_sorry={theorems_proved}\n"
        f"theorems_total={theorems_total}\n"
        f"lean_harness_ok={harness.success}\n"
        f"sorry_in_source={sorry_left}\n",
        encoding="utf-8",
    )

    return ProveResult(
        success=full_success,
        iterations_used=merge_count,
        final_lean_path=lean_file,
        history=history,
        error_message=err,
        theorems_total=theorems_total,
        theorems_proved=theorems_proved,
        lean_harness_ok=harness.success,
    )


def _sorry_theorem_names(module: str) -> list[str]:
    """Return names of theorems/lemmas that still use sorry."""
    return re.findall(
        r"(?:theorem|lemma)\s+(\w+)[^:]*:=\s*by\s+sorry",
        module,
    )


def _build_commit_message(sorry_names: list[str]) -> str:
    if sorry_names:
        still_open = ", ".join(f"`{n}`" for n in sorry_names)
        return (
            f"The following theorems still use sorry: {still_open}. "
            "You must now emit a ```lean block containing your best current proof "
            "for every theorem — replace `by sorry` with your best tactic proof for "
            "each, even if incomplete. Do not call lean_check again in this turn. "
            "The pipeline will merge your block and continue."
        )
    return (
        "Emit a ```lean block now containing all theorems with your best current proofs. "
        "Do not call lean_check in this turn."
    )
