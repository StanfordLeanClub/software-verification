"""Prompt template: close proofs given full module + compiler errors."""


def prove_prompt(
    *,
    lean_module: str,
    compiler_stdout: str,
    compiler_stderr: str,
    iteration: int,
) -> list[dict[str, str]]:
    system = (
        "You are fixing a Lean 4 file until it typechecks and has no `sorry`. "
        "`import Mathlib` is available; use Mathlib tactics and lemmas (e.g. `linarith`, `ring`, `omega`, `simp`, `decide`, `rfl`). "
        "Return the **entire** updated module in one ```lean fenced block starting with imports. "
        "If you only patch proofs, you may return just the `theorem`/`lemma` declarations; the pipeline merges them after "
        "the `/-! Generated theorems -/` marker and preserves the rest of the current file. "
        "Do not emit multiple ```lean sketches before the final answer — one primary block is best. "
        "Do not omit the translated `def` or `#eval` tests unless the compiler shows they are wrong."
    )
    user = (
        f"Iteration: {iteration}\n\n"
        "Current Lean module:\n```lean\n"
        f"{lean_module.strip()}\n```\n\n"
        "Lean stdout:\n```\n"
        f"{compiler_stdout.strip()}\n```\n\n"
        "Lean stderr:\n```\n"
        f"{compiler_stderr.strip()}\n```\n"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
