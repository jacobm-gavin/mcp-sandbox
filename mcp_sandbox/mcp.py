from __future__ import annotations

import asyncio
import os
import tempfile
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

from fastmcp import Client
from fastmcp.client.messages import MessageHandler
from fastmcp.client.transports import StdioTransport

from .schemas import MCPServerConfig, ServerIssue, ToolCatalogItem
from .utils import compact_jsonable, safe_tool_name


class MCPError(RuntimeError):
    """Raised when an MCP server cannot be used."""


def _serialize_model(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return compact_jsonable(value.model_dump(mode="json", exclude_none=True))
    return compact_jsonable(value)


class SessionMessageRecorder(MessageHandler):
    def __init__(self) -> None:
        self.notifications: deque[dict[str, Any]] = deque(maxlen=30)

    async def on_notification(self, message: Any) -> None:
        self.notifications.append(_serialize_model(message))

    async def on_exception(self, message: Exception) -> None:
        self.notifications.append({"type": "exception", "error": str(message)})


@dataclass(slots=True)
class ToolBinding:
    exposed_name: str
    raw_name: str
    server: MCPServerConfig
    description: str
    input_schema: dict[str, Any]

    def to_catalog_item(self) -> ToolCatalogItem:
        return ToolCatalogItem(
            exposed_name=self.exposed_name,
            raw_name=self.raw_name,
            server_id=self.server.id,
            server_name=self.server.name,
            server_alias=self.server.alias,
            description=self.description,
            input_schema=self.input_schema,
        )

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.exposed_name,
                "description": self.description or f"MCP tool {self.raw_name}",
                "parameters": self.input_schema or {"type": "object", "properties": {}},
            },
        }


class MCPClientSession:
    def __init__(self, server: MCPServerConfig) -> None:
        self.server = server
        self._start_lock = asyncio.Lock()
        self.client: Client | None = None
        self.transport: StdioTransport | None = None
        self.message_recorder: SessionMessageRecorder | None = None
        self.protocol_version: str | None = None
        self.server_info: dict[str, Any] = {}
        self.last_start_duration_ms: int | None = None
        self.stderr_log_path: Path | None = None

    def signature(self) -> tuple[Any, ...]:
        return (
            self.server.command,
            tuple(self.server.args),
            self.server.cwd,
            tuple(sorted(self.server.env.items())),
            self.server.timeout_seconds,
        )

    async def ensure_started(self) -> None:
        async with self._start_lock:
            if self.client and self.client.is_connected():
                return

            await self.stop()

            self.message_recorder = SessionMessageRecorder()
            self.stderr_log_path = Path(tempfile.gettempdir()) / (
                f"mcp-sandbox-{self.server.id}-{uuid4().hex}.stderr.log"
            )
            self.transport = StdioTransport(
                command=self.server.command,
                args=list(self.server.args),
                env={**os.environ, **self.server.env},
                cwd=self.server.cwd or None,
                keep_alive=True,
                log_file=self.stderr_log_path,
            )
            self.client = Client(
                self.transport,
                timeout=self.server.timeout_seconds,
                init_timeout=max(self.server.timeout_seconds, 10.0),
                message_handler=self.message_recorder,
            )

            start = perf_counter()
            try:
                await self.client.__aenter__()
                init_result = self.client.initialize_result or await self.client.initialize()
            except FileNotFoundError as exc:
                await self.stop()
                raise MCPError(
                    f"Command not found for server '{self.server.name}': {self.server.command}"
                ) from exc
            except OSError as exc:
                await self.stop()
                raise MCPError(
                    f"Could not start server '{self.server.name}': {exc}"
                ) from exc
            except Exception as exc:
                await self.stop()
                raise MCPError(
                    f"Failed to initialize '{self.server.name}': {exc}"
                ) from exc

            self.protocol_version = init_result.protocolVersion
            self.server_info = _serialize_model(init_result.serverInfo)
            self.last_start_duration_ms = int((perf_counter() - start) * 1000)

    async def stop(self) -> None:
        client = self.client
        self.client = None
        self.transport = None
        self.message_recorder = None
        self.protocol_version = None
        self.server_info = {}
        self.last_start_duration_ms = None
        stderr_log_path = self.stderr_log_path
        self.stderr_log_path = None

        if client:
            try:
                await client.close()
            except Exception:
                pass

        if stderr_log_path and stderr_log_path.exists():
            try:
                stderr_log_path.unlink()
            except OSError:
                pass

    async def list_tools(self) -> list[dict[str, Any]]:
        await self.ensure_started()
        assert self.client is not None
        try:
            return [
                _serialize_model(tool)
                for tool in await self.client.list_tools()
            ]
        except Exception as exc:
            await self.stop()
            raise MCPError(
                f"Could not list tools for server '{self.server.name}': {exc}"
            ) from exc

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        await self.ensure_started()
        assert self.client is not None
        try:
            result = await self.client.call_tool(
                name,
                compact_jsonable(arguments),
                timeout=self.server.timeout_seconds,
                raise_on_error=False,
            )
        except Exception as exc:
            await self.stop()
            raise MCPError(
                f"Could not execute tool '{name}' on server '{self.server.name}': {exc}"
            ) from exc

        return {
            "content": [_serialize_model(item) for item in result.content],
            "structuredContent": compact_jsonable(result.structured_content),
            "data": compact_jsonable(result.data),
            "meta": compact_jsonable(result.meta),
            "isError": result.is_error,
        }

    def debug_snapshot(self) -> dict[str, Any]:
        return {
            "protocol_version": self.protocol_version,
            "server_info": self.server_info,
            "stderr_tail": self._read_stderr_tail(),
            "notifications": list(self.message_recorder.notifications)
            if self.message_recorder
            else [],
            "start_duration_ms": self.last_start_duration_ms,
        }

    def _read_stderr_tail(self) -> list[str]:
        if not self.stderr_log_path or not self.stderr_log_path.exists():
            return []

        try:
            lines = self.stderr_log_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []

        return lines[-60:]


class MCPRegistry:
    def __init__(self) -> None:
        self._sessions: dict[str, MCPClientSession] = {}
        self._lock = asyncio.Lock()

    async def shutdown(self) -> None:
        async with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        await asyncio.gather(*(session.stop() for session in sessions), return_exceptions=True)

    async def invalidate(self, server_id: str) -> None:
        async with self._lock:
            session = self._sessions.pop(server_id, None)
        if session:
            await session.stop()

    async def discover_tools(
        self, servers: list[MCPServerConfig]
    ) -> tuple[list[ToolBinding], list[ServerIssue]]:
        enabled_servers = [server for server in servers if server.enabled]
        results = await asyncio.gather(
            *(self._discover_server(server) for server in enabled_servers),
            return_exceptions=True,
        )

        bindings: list[ToolBinding] = []
        issues: list[ServerIssue] = []
        taken_names: set[str] = set()

        for server, result in zip(enabled_servers, results):
            if isinstance(result, Exception):
                issues.append(
                    ServerIssue(
                        server_id=server.id,
                        server_name=server.name,
                        error=str(result),
                    )
                )
                continue

            for tool in result:
                exposed_name = safe_tool_name(
                    server.alias or server.name,
                    tool.get("name", "tool"),
                    taken_names,
                )
                bindings.append(
                    ToolBinding(
                        exposed_name=exposed_name,
                        raw_name=tool.get("name", exposed_name),
                        server=server,
                        description=tool.get("description", ""),
                        input_schema=tool.get(
                            "inputSchema", {"type": "object", "properties": {}}
                        ),
                    )
                )

        bindings.sort(key=lambda item: (item.server.name.lower(), item.raw_name.lower()))
        return bindings, issues

    async def refresh_server(
        self, server: MCPServerConfig
    ) -> tuple[list[ToolBinding], ServerIssue | None]:
        try:
            raw_tools = await self._discover_server(server)
        except Exception as exc:
            return [], ServerIssue(server_id=server.id, server_name=server.name, error=str(exc))

        taken: set[str] = set()
        bindings = [
            ToolBinding(
                exposed_name=safe_tool_name(
                    server.alias or server.name,
                    tool.get("name", "tool"),
                    taken,
                ),
                raw_name=tool.get("name", "tool"),
                server=server,
                description=tool.get("description", ""),
                input_schema=tool.get("inputSchema", {"type": "object", "properties": {}}),
            )
            for tool in raw_tools
        ]
        return bindings, None

    async def call_tool(
        self, binding: ToolBinding, arguments: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        session = await self._get_session(binding.server)
        result = await session.call_tool(binding.raw_name, arguments)
        return result, session.debug_snapshot()

    async def _discover_server(self, server: MCPServerConfig) -> list[dict[str, Any]]:
        session = await self._get_session(server)
        return await session.list_tools()

    async def _get_session(self, server: MCPServerConfig) -> MCPClientSession:
        async with self._lock:
            session = self._sessions.get(server.id)
            if session and session.signature() != (
                server.command,
                tuple(server.args),
                server.cwd,
                tuple(sorted(server.env.items())),
                server.timeout_seconds,
            ):
                self._sessions.pop(server.id, None)
                old_session = session
            else:
                old_session = None

            if not session or old_session:
                session = MCPClientSession(server)
                self._sessions[server.id] = session

        if old_session:
            await old_session.stop()

        return session
