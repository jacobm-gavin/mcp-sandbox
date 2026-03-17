from __future__ import annotations

import re
from typing import Any


def slugify(value: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", value.strip().lower()).strip("_")
    return cleaned or fallback


def dedupe_name(base: str, taken: set[str], max_length: int = 64) -> str:
    candidate = base[:max_length]
    if candidate not in taken:
        taken.add(candidate)
        return candidate

    index = 2
    while True:
        suffix = f"_{index}"
        trimmed = base[: max_length - len(suffix)]
        candidate = f"{trimmed}{suffix}"
        if candidate not in taken:
            taken.add(candidate)
            return candidate
        index += 1


def safe_tool_name(namespace: str, tool_name: str, taken: set[str]) -> str:
    base = f"{slugify(namespace, 'server')}__{slugify(tool_name, 'tool')}"
    return dedupe_name(base, taken)


def compact_jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): compact_jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [compact_jsonable(item) for item in value]
    return value
