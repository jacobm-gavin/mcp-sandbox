from __future__ import annotations

import json
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from .llm import OpenAICompatClient
from .mcp import MCPRegistry, ToolBinding
from .schemas import (
    ConversationMessage,
    MCPServerConfig,
    ModelConfig,
    ServerIssue,
    ToolCatalogItem,
    TraceEvent,
)


MAX_TOOL_ROUNDS = 8


@dataclass(slots=True)
class ChatRunResult:
    assistant_message: ConversationMessage
    updated_messages: list[dict[str, Any]]
    trace: list[TraceEvent]
    tools: list[ToolCatalogItem]
    issues: list[ServerIssue]


def make_trace(
    kind: str,
    title: str,
    summary: str,
    payload: Any = None,
) -> TraceEvent:
    return TraceEvent(kind=kind, title=title, summary=summary, payload=payload)


def normalize_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            else:
                parts.append(json.dumps(item, ensure_ascii=False))
        return "\n".join(part for part in parts if part).strip()
    if content is None:
        return ""
    return str(content).strip()


def parse_arguments(raw_arguments: Any) -> dict[str, Any]:
    if raw_arguments is None:
        return {}
    if isinstance(raw_arguments, dict):
        return raw_arguments
    if isinstance(raw_arguments, str):
        if not raw_arguments.strip():
            return {}
        parsed = json.loads(raw_arguments)
        if not isinstance(parsed, dict):
            raise ValueError("Tool arguments must decode to a JSON object.")
        return parsed
    raise ValueError("Tool arguments must be a JSON object.")


def encode_tool_result(result: dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False)


def summarize_model_response(response: dict[str, Any]) -> str:
    choice = (response.get("choices") or [{}])[0]
    message = choice.get("message", {})
    tool_calls = message.get("tool_calls") or []
    text = normalize_content(message.get("content"))
    if tool_calls:
        return f"Returned {len(tool_calls)} tool call(s)."
    if text:
        return f"Returned {len(text)} characters of assistant text."
    return "Returned an empty assistant message."


async def run_chat_turn(
    history: list[dict[str, Any]],
    user_message: str,
    config: ModelConfig,
    servers: list[MCPServerConfig],
    registry: MCPRegistry,
    llm_client: OpenAICompatClient,
) -> ChatRunResult:
    trace: list[TraceEvent] = []
    tool_bindings, issues = await registry.discover_tools(servers)
    tool_catalog = [binding.to_catalog_item() for binding in tool_bindings]
    tool_lookup = {binding.exposed_name: binding for binding in tool_bindings}

    trace.append(
        make_trace(
            "tool_catalog",
            "Loaded tool catalog",
            f"Exposed {len(tool_bindings)} tool(s) from {sum(server.enabled for server in servers)} enabled server(s).",
            tool_catalog,
        )
    )

    if issues:
        trace.append(
            make_trace(
                "server_issues",
                "Some MCP servers could not be loaded",
                f"{len(issues)} server issue(s) detected.",
                issues,
            )
        )

    messages = [*history, {"role": "user", "content": user_message.strip()}]

    for round_index in range(1, MAX_TOOL_ROUNDS + 1):
        payload: dict[str, Any] = {
            "model": config.model,
            "messages": [],
            "temperature": config.temperature,
            "max_tokens": config.max_tokens,
            "stream": False,
        }

        if config.system_prompt:
            payload["messages"].append({"role": "system", "content": config.system_prompt})

        payload["messages"].extend(messages)

        if tool_bindings:
            payload["tools"] = [binding.to_openai_tool() for binding in tool_bindings]
            payload["tool_choice"] = "auto"
            payload["parallel_tool_calls"] = False

        trace.append(
            make_trace(
                "model_request",
                f"Model request {round_index}",
                f"Sent {len(payload['messages'])} message(s) and {len(tool_bindings)} tool definition(s).",
                payload,
            )
        )

        response = await llm_client.create_chat_completion(config, payload)
        trace.append(
            make_trace(
                "model_response",
                f"Model response {round_index}",
                summarize_model_response(response),
                response,
            )
        )

        choice = (response.get("choices") or [{}])[0]
        message = choice.get("message", {})
        content = normalize_content(message.get("content"))
        tool_calls = message.get("tool_calls") or []

        if tool_calls:
            assistant_message: dict[str, Any] = {"role": "assistant", "tool_calls": tool_calls}
            if content:
                assistant_message["content"] = content
            messages.append(assistant_message)
            trace.append(
                make_trace(
                    "assistant_tool_plan",
                    "Assistant selected tools",
                    f"Queued {len(tool_calls)} tool call(s).",
                    tool_calls,
                )
            )

            for tool_call in tool_calls:
                function_payload = tool_call.get("function") or {}
                exposed_name = function_payload.get("name", "")
                binding: ToolBinding | None = tool_lookup.get(exposed_name)

                try:
                    arguments = parse_arguments(function_payload.get("arguments"))
                except Exception as exc:
                    arguments = {}
                    result = {
                        "content": [{"type": "text", "text": f"Argument parsing failed: {exc}"}],
                        "isError": True,
                    }
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.get("id", exposed_name),
                            "content": encode_tool_result(result),
                        }
                    )
                    trace.append(
                        make_trace(
                            "tool_call",
                            exposed_name or "invalid_tool",
                            "The model returned malformed tool arguments.",
                            {
                                "tool_call": tool_call,
                                "result": result,
                            },
                        )
                    )
                    continue

                if not binding:
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": f"Tool '{exposed_name}' is not available in the current catalog.",
                            }
                        ],
                        "isError": True,
                    }
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.get("id", exposed_name),
                            "content": encode_tool_result(result),
                        }
                    )
                    trace.append(
                        make_trace(
                            "tool_call",
                            exposed_name or "missing_tool",
                            "The requested tool name was not found.",
                            {
                                "tool_call": tool_call,
                                "result": result,
                            },
                        )
                    )
                    continue

                start = perf_counter()
                try:
                    result, debug_snapshot = await registry.call_tool(binding, arguments)
                    summary = "Tool call completed successfully."
                except Exception as exc:
                    result = {
                        "content": [{"type": "text", "text": f"Tool execution failed: {exc}"}],
                        "isError": True,
                    }
                    debug_snapshot = {}
                    summary = "Tool execution failed."

                duration_ms = int((perf_counter() - start) * 1000)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.get("id", exposed_name),
                        "content": encode_tool_result(result),
                    }
                )
                trace.append(
                    make_trace(
                        "tool_call",
                        exposed_name,
                        f"{summary} Duration: {duration_ms} ms.",
                        {
                            "server": binding.server.model_dump(),
                            "tool_call": tool_call,
                            "arguments": arguments,
                            "result": result,
                            "duration_ms": duration_ms,
                            "debug": debug_snapshot,
                        },
                    )
                )
            continue

        assistant_text = content or "(No assistant text returned.)"
        messages.append({"role": "assistant", "content": assistant_text})
        return ChatRunResult(
            assistant_message=ConversationMessage(role="assistant", content=assistant_text),
            updated_messages=messages,
            trace=trace,
            tools=tool_catalog,
            issues=issues,
        )

    raise RuntimeError("Model exceeded the maximum number of tool rounds.")
