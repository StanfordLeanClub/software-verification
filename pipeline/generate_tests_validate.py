"""Check that generated Lean #eval and C lines use the same arguments per RESULT id."""

from __future__ import annotations

import re


def _parse_lean_result_calls(lines: list[str], function_name: str) -> dict[int, str]:
    """Map RESULT id -> argument span after ``function_name`` (inside ``{...}``)."""
    esc = re.escape(function_name)
    pat = re.compile(r"RESULT\s+(\d+)\s*\{\s*" + esc + r"\s+([^}]+)\}")
    out: dict[int, str] = {}
    for line in lines:
        for m in pat.finditer(line):
            out[int(m.group(1))] = m.group(2).strip()
    return out


def _parse_c_printf_calls(lines: list[str], function_name: str) -> dict[int, str]:
    """Map RESULT id -> argument span inside ``function_name(...)`` for matching printf lines."""
    esc = re.escape(function_name)
    pat = re.compile(
        r'printf\s*\(\s*"([^"]*)"\s*,\s*' + esc + r"\s*\(\s*([^)]*)\s*\)",
        re.IGNORECASE,
    )
    out: dict[int, str] = {}
    for line in lines:
        m = pat.search(line)
        if not m:
            continue
        fmt, args = m.group(1), m.group(2)
        m2 = re.search(r"RESULT\s+(\d+)", fmt)
        if m2:
            out[int(m2.group(1))] = args.strip()
    return out


def _args_semantically_equal(lean_args: str, c_args: str) -> bool:
    """Compare argument text from Lean vs C (spacing, parens, commas)."""
    li = [int(x) for x in re.findall(r"-?\d+", lean_args)]
    ci = [int(x) for x in re.findall(r"-?\d+", c_args)]
    if li and ci:
        return li == ci
    if li or ci:
        return False

    def norm(s: str) -> str:
        s = s.lower().strip()
        s = re.sub(r"\s+", " ", s)
        s = s.replace(",", " ")
        s = re.sub(r"\s+", " ", s).strip()
        return s

    def strip_outer_parens(s: str) -> str:
        s = s.strip()
        if s.startswith("(") and s.endswith(")") and s.count("(") == 1:
            return s[1:-1].strip()
        return s

    return norm(strip_outer_parens(lean_args)) == norm(strip_outer_parens(c_args))


def validate_paired_test_arguments(
    *,
    lean_eval_lines: list[str],
    c_lines: list[str],
    function_name: str,
) -> list[str]:
    """
    Return a list of human-readable errors; empty if Lean and C agree on arguments per RESULT id.
    """
    errors: list[str] = []
    lean_map = _parse_lean_result_calls(lean_eval_lines, function_name)
    c_map = _parse_c_printf_calls(c_lines, function_name)

    if not lean_map:
        errors.append(
            f"Could not parse Lean #eval lines: expected s! string with RESULT <id> "
            f"followed by `{{{function_name} <args>}}` interpolation."
        )
    if not c_map:
        errors.append(
            f'Could not parse any printf("RESULT ...", {function_name}(...)) pattern from C lines.'
        )
    if errors:
        return errors

    lean_ids = set(lean_map)
    c_ids = set(c_map)
    if lean_ids != c_ids:
        errors.append(
            "RESULT id sets differ between Lean and C: "
            f"lean_only={sorted(lean_ids - c_ids)}, c_only={sorted(c_ids - lean_ids)}."
        )
        return errors

    for rid in sorted(lean_ids):
        la, ca = lean_map[rid], c_map[rid]
        if not _args_semantically_equal(la, ca):
            errors.append(
                f"RESULT {rid}: argument mismatch — Lean `{function_name} {la}` vs C `{function_name}({ca})`."
            )

    return errors
