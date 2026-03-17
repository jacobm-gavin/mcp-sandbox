from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any


class ConversationManager:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._sessions: dict[str, list[dict[str, Any]]] = {}

    async def get(self, conversation_id: str) -> list[dict[str, Any]]:
        async with self._lock:
            return deepcopy(self._sessions.get(conversation_id, []))

    async def save(self, conversation_id: str, messages: list[dict[str, Any]]) -> None:
        async with self._lock:
            self._sessions[conversation_id] = deepcopy(messages)

    async def clear(self, conversation_id: str) -> None:
        async with self._lock:
            self._sessions.pop(conversation_id, None)
