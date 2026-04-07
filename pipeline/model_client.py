"""Single abstraction for OpenAI-compatible chat completions + JSONL logging."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from openai import OpenAI

from pipeline.config import ModelConfig


def _content_for_json_log(raw: Any) -> Any:
    """Make message ``content`` JSON-safe.

    Mistral ``reasoning_effort=high`` returns ``content`` as a list of parts
    (``thinking`` + ``text``).  Pydantic's ``model_dump(mode='json')`` on the
    OpenAI SDK message then emits ``PydanticSerializationUnexpectedValue`` because
    the schema field is typed as ``str``.  We serialize manually instead.
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        parts: list[dict[str, Any]] = []
        for part in raw:
            if isinstance(part, dict):
                ptype = part.get("type")
                text = part.get("text")
                parts.append({"type": ptype, "text": text if text is None else str(text)})
            else:
                ptype = getattr(part, "type", None)
                text_piece = getattr(part, "text", None)
                parts.append(
                    {"type": ptype, "text": None if text_piece is None else str(text_piece)}
                )
        return parts
    return str(raw)


def _tool_calls_for_json_log(tool_calls: Any) -> list[dict[str, Any]] | None:
    if not tool_calls:
        return None
    out: list[dict[str, Any]] = []
    for tc in tool_calls:
        fn = getattr(tc, "function", None)
        out.append(
            {
                "id": getattr(tc, "id", None),
                "type": getattr(tc, "type", None),
                "function": {
                    "name": getattr(fn, "name", None) if fn is not None else None,
                    "arguments": getattr(fn, "arguments", None) if fn is not None else None,
                },
            }
        )
    return out


def _jsonable_chat_message(m: Any) -> Any:
    """Convert OpenAI SDK pydantic message objects to plain JSON-serializable dicts.

    Do **not** use ``model_dump(mode='json')`` on assistant messages: providers
    that return multipart ``content`` trigger pydantic serializer warnings and
    may coerce values incorrectly.
    """
    if isinstance(m, dict):
        return m
    role = getattr(m, "role", "unknown")
    content = _content_for_json_log(getattr(m, "content", None))
    out: dict[str, Any] = {"role": role, "content": content}
    tc = _tool_calls_for_json_log(getattr(m, "tool_calls", None))
    if tc:
        out["tool_calls"] = tc
    return out


def _jsonable_messages(messages: list[Any]) -> list[Any]:
    return [_jsonable_chat_message(m) for m in messages]


def _assistant_message_text(choice: Any) -> str:
    """Turn chat completion message content into a single string.

    Mistral ``reasoning_effort=high`` can return ``content`` as a list of parts
    (e.g. ``thinking`` + ``text``); we keep only ``text`` parts for downstream
    Lean fence parsing. Plain string content is returned as-is.
    """
    msg = choice.message
    raw = msg.content
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        texts: list[str] = []
        for part in raw:
            ptype: str | None
            text_piece: Any
            if isinstance(part, dict):
                ptype = part.get("type")
                text_piece = part.get("text")
            else:
                ptype = getattr(part, "type", None)
                text_piece = getattr(part, "text", None)
            if ptype == "text" and text_piece is not None:
                texts.append(str(text_piece))
        return "\n".join(texts)
    return str(raw)


# Mistral (Leanstral) returns 400 if an assistant turn has neither usable content nor tool_calls.
# Empty string is often treated as missing; tool-only turns must not use content: null.
_ASSISTANT_TEXT_PLACEHOLDER = " "


def _assistant_content_for_history(text: str, *, has_tool_calls: bool) -> str:
    """Normalize text for a stored assistant message so the next API request is valid."""
    if has_tool_calls:
        return text if text else ""
    if text.strip():
        return text
    return _ASSISTANT_TEXT_PLACEHOLDER


def _assistant_message_to_dict(choice: Any) -> dict[str, Any]:
    """Build a plain assistant message for the next API request.

    Re-appending raw SDK ``choice.message`` with multipart ``content`` (e.g.
    ``thinking`` + ``text``) makes the OpenAI client emit pydantic serializer
    warnings when serializing ``messages``.
    """
    msg = choice.message
    text = _assistant_message_text(choice)
    tool_calls = getattr(msg, "tool_calls", None) or []
    has_tc = bool(tool_calls)
    out: dict[str, Any] = {
        "role": "assistant",
        "content": _assistant_content_for_history(text, has_tool_calls=has_tc),
    }
    if tool_calls:
        serialized: list[dict[str, Any]] = []
        for tc in tool_calls:
            fn = getattr(tc, "function", None)
            serialized.append(
                {
                    "id": getattr(tc, "id", None),
                    "type": getattr(tc, "type", "function"),
                    "function": {
                        "name": getattr(fn, "name", None) if fn is not None else None,
                        "arguments": getattr(fn, "arguments", None) if fn is not None else "{}",
                    },
                }
            )
        out["tool_calls"] = serialized
    return out


# After a commit turn (assistant text, no tools), the next request must not end
# with role ``assistant`` — some OpenAI-compatible backends return 400
# ``invalid_request_message_order`` ("Expected last role User or Tool ...").
_COMMIT_CONTINUE_USER = (
    "Continue using lean_check as needed to complete the proofs."
)


class ModelClient:
    def __init__(
        self,
        log_path: Path,
        *,
        model: ModelConfig,
        llm_timeout: float,
        extra_chat_body: dict[str, Any] | None = None,
    ) -> None:
        self._model = model
        self._log_path = log_path
        self._extra_chat_body = dict(extra_chat_body) if extra_chat_body else None
        key = model.api_key.strip() or "not-needed"
        self._client = OpenAI(
            base_url=model.base_url,
            api_key=key,
            timeout=llm_timeout,
        )

    def complete_with_tools(
        self,
        messages: list[dict],
        tools: list[dict],
        tool_handlers: dict[str, Callable[[str], str]],
        *,
        stage: str,
        max_tool_rounds: int = 10,
        commit_interval: int | None = None,
        commit_message: str | None = None,
    ) -> str:
        """Run a tool-calling loop until the model stops or the budget is exhausted.

        If ``commit_interval`` is set, a user message (``commit_message``) is
        injected into the conversation every ``commit_interval`` tool rounds to
        force the model to emit a fenced Lean patch before continuing. The model
        is called without tools for that one turn so it cannot defer with another
        tool call. After it emits a fence, tools are re-enabled and the loop
        continues with remaining budget.

        Every API round is logged to the JSONL log under ``stage``.
        """
        msgs: list[Any] = list(messages)
        last_text = ""
        tool_rounds_since_commit = 0

        for round_idx in range(max_tool_rounds):
            # Inject commit prompt if interval reached.
            if (
                commit_interval is not None
                and commit_message is not None
                and tool_rounds_since_commit >= commit_interval
                and round_idx > 0
            ):
                msgs.append({"role": "user", "content": commit_message})
                kwargs: dict[str, Any] = {
                    "model": self._model.model_name,
                    "messages": msgs,
                    # No tools — force a text response with a fenced block.
                }
                if self._extra_chat_body:
                    kwargs["extra_body"] = dict(self._extra_chat_body)
                resp = self._client.chat.completions.create(**kwargs)
                choice = resp.choices[0]
                content = _assistant_message_text(choice)
                last_text = content or last_text
                usage: dict[str, Any] | None = None
                if resp.usage is not None:
                    usage = {
                        "prompt_tokens": resp.usage.prompt_tokens,
                        "completion_tokens": resp.usage.completion_tokens,
                        "total_tokens": resp.usage.total_tokens,
                    }
                self._append_log(
                    stage=f"{stage}_commit_{round_idx}",
                    messages=msgs,
                    response=content,
                    usage=usage,
                    extra_chat_body=self._extra_chat_body,
                )
                msgs.append(
                    {
                        "role": "assistant",
                        "content": _assistant_content_for_history(
                            content, has_tool_calls=False
                        ),
                    }
                )
                tool_rounds_since_commit = 0
                # If remaining budget is exhausted after commit, return now.
                if round_idx >= max_tool_rounds - 1:
                    return last_text
                # Next completion must see User or Tool last, not Assistant.
                msgs.append({"role": "user", "content": _COMMIT_CONTINUE_USER})
                continue

            kwargs = {
                "model": self._model.model_name,
                "messages": msgs,
                "tools": tools,
            }
            if self._extra_chat_body:
                kwargs["extra_body"] = dict(self._extra_chat_body)
            resp = self._client.chat.completions.create(**kwargs)
            choice = resp.choices[0]
            content = _assistant_message_text(choice)
            last_text = content or last_text

            usage = None
            if resp.usage is not None:
                usage = {
                    "prompt_tokens": resp.usage.prompt_tokens,
                    "completion_tokens": resp.usage.completion_tokens,
                    "total_tokens": resp.usage.total_tokens,
                }
            self._append_log(
                stage=f"{stage}_tool_round_{round_idx}",
                messages=msgs,
                response=content,
                usage=usage,
                extra_chat_body=self._extra_chat_body,
            )

            tool_calls = getattr(choice.message, "tool_calls", None) or []
            if not tool_calls:
                return content

            msgs.append(_assistant_message_to_dict(choice))

            for tc in tool_calls:
                fn_name: str = tc.function.name
                fn_args: str = tc.function.arguments or "{}"
                handler = tool_handlers.get(fn_name)
                if handler is None:
                    result = f"Unknown tool: {fn_name!r}"
                else:
                    try:
                        result = handler(fn_args)
                    except Exception as exc:  # noqa: BLE001
                        result = f"Tool error: {exc}"
                msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": result,
                    }
                )

            tool_rounds_since_commit += 1

        return last_text

    def complete(self, messages: list[dict[str, str]], *, stage: str) -> str:
        kwargs: dict[str, Any] = {
            "model": self._model.model_name,
            "messages": messages,
        }
        if self._extra_chat_body:
            kwargs["extra_body"] = dict(self._extra_chat_body)
        resp = self._client.chat.completions.create(**kwargs)
        choice = resp.choices[0]
        content = _assistant_message_text(choice)
        usage: dict[str, Any] | None = None
        if resp.usage is not None:
            usage = {
                "prompt_tokens": resp.usage.prompt_tokens,
                "completion_tokens": resp.usage.completion_tokens,
                "total_tokens": resp.usage.total_tokens,
            }
        self._append_log(
            stage=stage,
            messages=messages,
            response=content,
            usage=usage,
            extra_chat_body=self._extra_chat_body,
        )
        return content

    def _append_log(
        self,
        *,
        stage: str,
        messages: list[Any],
        response: str,
        usage: dict[str, Any] | None,
        extra_chat_body: dict[str, Any] | None = None,
    ) -> None:
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        record: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "stage": stage,
            "model": self._model.model_name,
            "base_url": self._model.base_url,
            "messages": _jsonable_messages(messages),
            "response": response,
            "usage": usage,
        }
        if extra_chat_body:
            record["extra_chat_body"] = extra_chat_body
        with self._log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
