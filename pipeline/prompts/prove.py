"""Prompt template: close proofs given full module + compiler errors."""


def prove_prompt(
    *,
    lean_module: str,
    compiler_stdout: str,
    compiler_stderr: str,
    iteration: int,
    failing_theorems: str | None = None,
    sorry_names: list[str] | None = None,
) -> list[dict[str, str]]:
    system = (
        "You are proving theorems in a Lean 4 file until it typechecks with no `sorry`. "
        "`import Mathlib` is available.\n\n"
        "REQUIRED: You must end every response with a ```lean block containing ALL theorems "
        "with your current best proofs. This is mandatory — the pipeline can only record "
        "progress from fenced blocks. If you have not fully proved a theorem yet, emit your "
        "best partial attempt rather than `by sorry`. Never end a response with only tool "
        "calls and no fence.\n\n"
        "Workflow:\n"
        "1. Pick one sorry theorem to work on.\n"
        "2. Call `lean_check` with just that theorem and your attempted proof to get feedback.\n"
        "3. Iterate on that theorem until lean_check returns OK.\n"
        "4. When periodically prompted to commit, emit a ```lean block with ALL theorems — "
        "   proved ones with real proofs, unfinished ones with your best current attempt.\n"
        "5. Continue with the next sorry theorem.\n\n"
        "Tactic reference:\n"
        "- Branch cases: `simp [if_pos h, if_neg h]`, `split`, `by_cases h : cond`\n"
        "- Simple arithmetic/equalities: `ring`, `omega`, `rfl`\n"
        "- Ground computations with no free variables: `decide` or `native_decide` (fast, "
        "  try these first for concrete inputs like `f 0 = 0`)\n\n"
        "Fixed-width integers (`Int32`/`UInt32`/…) — follow this order:\n"
        "1. Ground terms (no variables): try `decide` or `native_decide` first.\n"
        "2. Inequalities with variables: coerce via `.toInt`/`.toNat`, apply Mathlib lemmas "
        "   like `Int32.toInt_le` / `UInt32.toNat_lt`, then close with `omega`.\n"
        "3. Sign splits: `by_cases h : x < 0`, simplify each branch, apply 1 or 2.\n"
        "4. `omega` and `norm_num` do NOT work on `Int32`/`UInt32` directly — coerce first.\n\n"
        "Text before `/-! Generated theorems -/` is never modified by the pipeline. "
        "Do not change `def` or `import` lines. Only replace `theorem`/`lemma` bodies. "
        "Do not add top-level helper lemmas — use `have` inside `by` blocks only."
    )

    if failing_theorems:
        # Focused view: only the theorems that are failing + their errors.
        error_section = (
            f"Failing theorems and their errors (focus on these):\n"
            f"```\n{failing_theorems.strip()}\n```\n\n"
            f"Full Lean module (for context — do not change the prefix):\n```lean\n"
            f"{lean_module.strip()}\n```\n"
        )
    else:
        error_section = (
            f"Current Lean module:\n```lean\n{lean_module.strip()}\n```\n\n"
            f"Lean stdout:\n```\n{compiler_stdout.strip()}\n```\n\n"
            f"Lean stderr:\n```\n{compiler_stderr.strip()}\n```\n"
        )

    user_parts: list[str] = [f"Iteration: {iteration}\n\n{error_section.rstrip()}"]
    if sorry_names:
        still_open = ", ".join(f"`{n}`" for n in sorry_names)
        user_parts.append(
            f"Theorems still using sorry: {still_open}. Work through them one at a time."
        )
    user = "\n\n".join(user_parts)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
