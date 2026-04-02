"""Single abstraction for OpenAI-compatible chat completions + JSONL logging."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openai import OpenAI

from pipeline.config import ModelConfig


class ModelClient:
    def __init__(
        self,
        log_path: Path,
        *,
        model: ModelConfig,
        llm_timeout: float,
    ) -> None:
        self._model = model
        self._log_path = log_path
        key = model.api_key.strip() or "not-needed"
        self._client = OpenAI(
            base_url=model.base_url,
            api_key=key,
            timeout=llm_timeout,
        )

    def complete(self, messages: list[dict[str, str]], *, stage: str) -> str:
        resp = self._client.chat.completions.create(
            model=self._model.model_name,
            messages=messages,
        )
        choice = resp.choices[0]
        content = choice.message.content or ""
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
        )
        return content

    def _append_log(
        self,
        *,
        stage: str,
        messages: list[dict[str, str]],
        response: str,
        usage: dict[str, Any] | None,
    ) -> None:
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "stage": stage,
            "model": self._model.model_name,
            "base_url": self._model.base_url,
            "messages": messages,
            "response": response,
            "usage": usage,
        }
        with self._log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
