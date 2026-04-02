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
        "Prefer tactics: omega, simp, decide, rfl, trivial, ring (if available — assume only Std). "
        "Return the **entire** updated module in one ```lean fenced block, including import line. "
        "Do not omit the translated function or tests; keep #eval lines intact unless they are wrong."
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
