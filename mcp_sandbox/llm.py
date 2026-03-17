from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib import error, request

from .schemas import ModelConfig


class OpenAICompatError(RuntimeError):
    """Raised when the OpenAI-compatible endpoint cannot be used."""


class OpenAICompatClient:
    async def create_chat_completion(
        self, config: ModelConfig, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._post_json, config, payload)

    def _post_json(self, config: ModelConfig, payload: dict[str, Any]) -> dict[str, Any]:
        endpoint = f"{config.base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if config.api_key:
            headers["Authorization"] = f"Bearer {config.api_key}"

        req = request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        try:
            with request.urlopen(req, timeout=config.timeout_seconds) as response:
                body = response.read().decode("utf-8")
        except error.HTTPError as exc:
            details = exc.read().decode("utf-8", errors="replace")
            raise OpenAICompatError(
                f"Model endpoint returned HTTP {exc.code}: {details}"
            ) from exc
        except error.URLError as exc:
            raise OpenAICompatError(
                f"Could not reach model endpoint {endpoint}: {exc.reason}"
            ) from exc

        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise OpenAICompatError(
                "Model endpoint returned invalid JSON."
            ) from exc
