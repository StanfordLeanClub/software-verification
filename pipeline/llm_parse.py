"""Extract fenced code blocks from LLM markdown responses."""

from __future__ import annotations

import re


def fenced_blocks(text: str, lang: str) -> list[str]:
    tag = re.escape(lang)
    pattern = rf"```{tag}\s*(?:\n)?(.*?)```"
    return [m.strip() for m in re.findall(pattern, text, flags=re.DOTALL | re.IGNORECASE)]


def first_fence(text: str, lang: str) -> str | None:
    blocks = fenced_blocks(text, lang)
    return blocks[0] if blocks else None


def lean_fence_then_c_fence(text: str) -> tuple[str | None, str | None]:
    """First ```lean block, then first ```c block after that fence (ordered parse)."""
    lean_m = re.search(r"```lean\s*(?:\n)?(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if not lean_m:
        return None, None
    lean_body = lean_m.group(1).strip()
    after = text[lean_m.end() :]
    c_m = re.search(r"```c\s*(?:\n)?(.*?)```", after, flags=re.DOTALL | re.IGNORECASE)
    if not c_m:
        return lean_body, None
    return lean_body, c_m.group(1).strip()
