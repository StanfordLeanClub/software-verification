"""Prompt template: generate paired Lean #eval and C lines for test output protocol."""


def generate_tests_prompt(
    *,
    c_source: str,
    lean_defs: str,
    function_name: str,
) -> list[dict[str, str]]:
    system = (
        "You generate paired tests for a C function and its Lean translation. "
        "Each test must print one line of the exact form: RESULT <id> <integer> "
        "where <id> is a non-negative integer test index (0,1,2,...) and <integer> is the expected "
        f"result of calling `{function_name}` on chosen inputs (C int range). "
        "For Lean: emit one or more full lines starting with `#eval` using `IO.println` "
        'with a string in s!"RESULT {n} {value}" style or equivalent so stdout shows RESULT lines. '
        "For C: emit lines for `main` body only: use printf to print the same RESULT lines "
        "(e.g. printf(\"RESULT 0 %d\\n\", ...);) and you may add assert(...) for the same equality. "
        "Output two fenced blocks in this order: first ```lean then ```c. "
        "Lean block: only #eval lines. C block: only statements (no function wrapper)."
    )
    user = (
        f"Function name: {function_name}\n\n"
        f"C source:\n```c\n{c_source.strip()}\n```\n\n"
        f"Lean definitions:\n```lean\n{lean_defs.strip()}\n```\n"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
