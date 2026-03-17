#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from typing import Any


TOOLS = [
    {
        "name": "echo_text",
        "description": "Echo the provided text back to the caller.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to echo back."}
            },
            "required": ["text"],
        },
    },
    {
        "name": "sum_numbers",
        "description": "Return the numeric sum of an array of numbers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "numbers": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Numbers to sum.",
                }
            },
            "required": ["numbers"],
        },
    },
    {
        "name": "current_timestamp",
        "description": "Return the current UTC timestamp.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def send(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def tool_result(text: str, structured: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if structured is not None:
        payload["structuredContent"] = structured
    return payload


def handle_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "echo_text":
        text = str(arguments.get("text", ""))
        return tool_result(text, {"echo": text})

    if name == "sum_numbers":
        numbers = arguments.get("numbers", [])
        if not isinstance(numbers, list):
            return {
                "content": [{"type": "text", "text": "`numbers` must be an array."}],
                "isError": True,
            }
        total = sum(float(item) for item in numbers)
        return tool_result(f"sum={total}", {"sum": total, "count": len(numbers)})

    if name == "current_timestamp":
        now = datetime.now(timezone.utc).isoformat()
        return tool_result(now, {"timestamp": now})

    return {
        "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
        "isError": True,
    }


def main() -> None:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue

        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            continue

        method = request.get("method")
        request_id = request.get("id")
        params = request.get("params") or {}

        if method == "initialize":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "protocolVersion": params.get("protocolVersion", "2024-11-05"),
                        "serverInfo": {
                            "name": "Mock MCP Server",
                            "version": "0.1.0",
                        },
                        "capabilities": {"tools": {}},
                    },
                }
            )
            continue

        if method == "notifications/initialized":
            continue

        if method == "tools/list":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {"tools": TOOLS},
                }
            )
            continue

        if method == "tools/call":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": handle_call(
                        str(params.get("name", "")),
                        params.get("arguments") or {},
                    ),
                }
            )
            continue

        if request_id is not None:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {
                        "code": -32601,
                        "message": f"Method not found: {method}",
                    },
                }
            )


if __name__ == "__main__":
    main()
