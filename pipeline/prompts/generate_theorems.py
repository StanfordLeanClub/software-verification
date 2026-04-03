"""Prompt template: theorem statements with sorry."""


def generate_theorems_prompt(
    *,
    lean_defs: str,
    function_name: str,
    max_theorems: int,
) -> list[dict[str, str]]:
    system = (
        "You write Lean 4 theorem statements about the given definitions. "
        "Use `sorry` for every proof body (no real proofs, no tactic scripts beyond `by sorry`). "
        "No imports. Use Int, Nat, and types from the definitions (they will live under `import Mathlib`).\n\n"
        "Output contract (strict — follow exactly):\n"
        "- Emit exactly one markdown fenced code block and nothing else: no title, no preamble, "
        "no explanation, no bullet lists, no second fence, no 'complete proof' section.\n"
        "- Use the fence tag `lean` or `lean4`.\n"
        "- Inside the fence: only `theorem` or `lemma` declarations (and optional `/--` doc comments "
        "directly above a declaration).\n"
        f"- Emit at most {max_theorems} declarations total; prefer the most informative properties "
        f"of `{function_name}` if you would otherwise include more.\n"
        "- Each declaration must end with `:= by sorry` on one line or split across lines only as needed "
        "for the signature; do not add extra lemmas or helper definitions."
    )
    user = (
        f"Function name of interest: {function_name}\n\n"
        f"Lean definitions:\n```lean\n{lean_defs.strip()}\n```\n"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
