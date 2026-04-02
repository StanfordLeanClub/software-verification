"""Proving loop: iterate LLM fixes until Lean checks and no sorry or budget exceeded."""

from __future__ import annotations

import re
from pathlib import Path

from pipeline.config import AppConfig
from pipeline.harnesses.lean import run_lean_harness
from pipeline.llm_parse import first_fence
from pipeline.model_client import ModelClient
from pipeline.prompts.prove import prove_prompt
from pipeline.types import ProveIterationResult, ProveResult


def _has_sorry(lean_text: str) -> bool:
    return bool(re.search(r"\bsorry\b", lean_text))


def run_prove_loop(
    *,
    prove_client: ModelClient,
    config: AppConfig,
    initial_module: str,
    run_dir: Path,
    lean_file: Path,
) -> ProveResult:
    history: list[ProveIterationResult] = []
    module = initial_module.strip()
    max_llm_rounds = config.limits.max_prove_iterations
    llm_round = 0

    while True:
        snap = run_dir / f"prove_check_{len(history):02d}.lean"
        snap.write_text(module, encoding="utf-8")
        harness = run_lean_harness(
            config=config,
            module_text=module,
            lean_file=lean_file,
        )
        sorry_left = _has_sorry(module)
        compiler_messages = f"{harness.stdout}\n{harness.stderr}".strip()
        history.append(
            ProveIterationResult(
                iteration=len(history),
                lean_module=module,
                harness_success=harness.success,
                sorry_remaining=sorry_left,
                compiler_messages=compiler_messages,
            )
        )

        if harness.success and not sorry_left:
            return ProveResult(
                success=True,
                iterations_used=llm_round,
                final_lean_path=lean_file,
                history=history,
                error_message=None,
            )

        if llm_round >= max_llm_rounds:
            return ProveResult(
                success=False,
                iterations_used=llm_round,
                final_lean_path=lean_file,
                history=history,
                error_message="Max proving iterations reached without closing all goals and sorry.",
            )

        messages = prove_prompt(
            lean_module=module,
            compiler_stdout=harness.stdout,
            compiler_stderr=harness.stderr,
            iteration=llm_round,
        )
        raw = prove_client.complete(messages, stage=f"prove_{llm_round}")
        (run_dir / f"stage_prove_{llm_round:02d}_raw.txt").write_text(raw, encoding="utf-8")
        new_mod = first_fence(raw, "lean")
        if new_mod:
            module = new_mod.strip()
        llm_round += 1
