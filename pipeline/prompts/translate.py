"""Prompt template: C function → Lean 4 definitions."""


def translate_prompt(*, c_source: str, function_name: str) -> list[dict[str, str]]:
    system = (
        "You translate small C99 functions to Lean 4. "
        "Use `import Std` assumptions: work in a module that already imports Std. "
        "Use Lean's `Int` for C `int`. Output exactly one markdown fenced block "
        "with language tag `lean` containing only definitions (no imports, no #eval, no theorems). "
        f"The main function must be named `{function_name}` with the same arity and intent as in C."
    )
    user = f"C source:\n```c\n{c_source.strip()}\n```\n"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
