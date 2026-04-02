"""Prompt template: theorem statements with sorry."""


def generate_theorems_prompt(*, lean_defs: str, function_name: str) -> list[dict[str, str]]:
    system = (
        "You write Lean 4 theorem statements about the given definitions. "
        "Use `sorry` for every proof. No imports. Use Std types (Int, Nat). "
        "Output a single ```lean fenced block containing only theorem declarations."
    )
    user = (
        f"Function name of interest: {function_name}\n\n"
        f"Lean definitions:\n```lean\n{lean_defs.strip()}\n```\n"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
