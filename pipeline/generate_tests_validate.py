"""Check that generated Lean #eval and C lines use the same arguments per RESULT id."""

from __future__ import annotations

import re


def _strip_fixed_width_type_names(s: str) -> str:
    """Remove ``Int32``/``UInt32``/… tokens so digits inside them are not picked up as literals."""
    return re.sub(r"\b(?:Int|UInt)(?:8|16|32|64)\b", " ", s)


def _split_c_args_top_level(args: str) -> list[str]:
    """Split a C argument list on commas not inside parentheses."""
    parts: list[str] = []
    depth = 0
    cur: list[str] = []
    for ch in args:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _c_atom_to_int(atom: str) -> int | None:
    """Best-effort: parse a single C expression that is a literal or simple ``a - b`` / ``a + b``."""
    p = atom.strip()
    if not p:
        return None
    compact = re.sub(r"\s+", "", p)
    if re.fullmatch(r"-?\d+", compact):
        return int(compact)
    m = re.fullmatch(r"(-?\d+)-(\d+)", compact)
    if m:
        return int(m.group(1)) - int(m.group(2))
    m = re.fullmatch(r"(-?\d+)\+(\d+)", compact)
    if m:
        return int(m.group(1)) + int(m.group(2))
    return None


def _c_args_int_values(c_args: str) -> list[int] | None:
    """Return integer values for each comma-separated C argument, or None if any part is unparseable."""
    atoms = _split_c_args_top_level(c_args)
    if not atoms:
        return None
    out: list[int] = []
    for a in atoms:
        v = _c_atom_to_int(a)
        if v is None:
            return None
        out.append(v)
    return out


def _lean_args_int_values(lean_args: str) -> list[int] | None:
    """Extract test-relevant integers from a Lean argument span (after stripping types and type names)."""
    lean_no_types = re.sub(r":\s*[A-Za-z_][A-Za-z0-9_]*", "", lean_args)
    lean_scrubbed = _strip_fixed_width_type_names(lean_no_types)
    nums = [int(x) for x in re.findall(r"-?\d+", lean_scrubbed)]
    return nums if nums else None


def _parse_lean_result_calls(lines: list[str], function_name: str) -> dict[int, str]:
    """Map RESULT id -> argument span after ``function_name`` (inside ``{...}``).

    Handles both ``{function_name args}`` and ``{(function_name args)}`` (outer parens
    that an LLM sometimes adds around the whole call expression).
    """
    outer_pat = re.compile(r"RESULT\s+(\d+)\s*\{([^}]+)\}")
    out: dict[int, str] = {}
    for line in lines:
        for m in outer_pat.finditer(line):
            rid = int(m.group(1))
            content = m.group(2).strip()
            # Strip one layer of outer parens: "(function_name ...)" → "function_name ..."
            if content.startswith("(") and content.endswith(")"):
                content = content[1:-1].strip()
            idx = content.find(function_name)
            if idx < 0:
                continue
            after = content[idx + len(function_name) :].strip()
            out[rid] = after
    return out


def _resolve_c_vars(args: str, all_lines: list[str], up_to_idx: int) -> str:
    """Substitute simple variable names in ``args`` using assignment statements visible at ``up_to_idx``.

    Scans semicolon-separated statements in ``all_lines[:up_to_idx+1]`` for
    patterns like ``a = -7`` and builds a variable map, then does a
    whole-word replacement on ``args``.  Only integer-literal assignments are
    resolved; anything more complex is left alone.
    """
    var_map: dict[str, str] = {}
    for line in all_lines[: up_to_idx + 1]:
        for stmt in line.split(";"):
            m = re.match(r"\s*([a-zA-Z_]\w*)\s*=\s*(-?\d+)\s*$", stmt.strip())
            if m:
                var_map[m.group(1)] = m.group(2)
    if not var_map:
        return args
    result = args
    # Replace longest names first to avoid partial substitutions (e.g. "ab" before "a").
    for var in sorted(var_map, key=len, reverse=True):
        result = re.sub(r"\b" + re.escape(var) + r"\b", var_map[var], result)
    return result


def _parse_c_printf_calls(lines: list[str], function_name: str) -> dict[int, str]:
    """Map RESULT id -> argument span inside ``function_name(...)`` for matching printf lines.

    When the argument span contains variable names rather than integer literals
    (e.g. ``saturating_add32(a, b)``), attempts to resolve the variables by
    scanning preceding assignment statements in the same block.
    """
    esc = re.escape(function_name)
    pat = re.compile(
        r'printf\s*\(\s*"([^"]*)"\s*,\s*' + esc + r"\s*\(\s*([^)]*)\s*\)",
        re.IGNORECASE,
    )
    out: dict[int, str] = {}
    for line_idx, line in enumerate(lines):
        m = pat.search(line)
        if not m:
            continue
        fmt, args = m.group(1), m.group(2)
        m2 = re.search(r"RESULT\s+(\d+)", fmt)
        if not m2:
            continue
        rid = int(m2.group(1))
        args = args.strip()
        # If any argument is non-numeric, try to resolve variables from context.
        if _c_args_int_values(args) is None:
            resolved = _resolve_c_vars(args, lines, line_idx)
            if _c_args_int_values(resolved) is not None:
                args = resolved
        out[rid] = args
    return out


def _args_semantically_equal(lean_args: str, c_args: str) -> bool:
    """Compare argument text from Lean vs C (spacing, parens, commas)."""
    li = _lean_args_int_values(lean_args)
    ci = _c_args_int_values(c_args)
    if li is not None and ci is not None:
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
