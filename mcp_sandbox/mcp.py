from __future__ import annotations

import asyncio
import json
import os
from collections import deque
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from .schemas import MCPServerConfig, ServerIssue, ToolCatalogItem
from .utils import compact_jsonable, safe_tool_name


SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)


class MCPError(RuntimeError):
    """Raised when an MCP server cannot be used."""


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
        self.process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._start_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._request_id = 0
        self.initialized = False
        self.protocol_version: str | None = None
        self.server_info: dict[str, Any] = {}
        self.stderr_tail: deque[str] = deque(maxlen=60)
        self.notification_tail: deque[dict[str, Any]] = deque(maxlen=30)
        self.last_start_duration_ms: int | None = None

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
            if (
                self.process
                and self.process.returncode is None
                and self.initialized
            ):
                return

            last_error: Exception | None = None
            for version in SUPPORTED_PROTOCOL_VERSIONS:
                try:
                    await self.stop()
                    start = perf_counter()
                    await self._spawn_process()
                    result = await self._request(
                        "initialize",
                        {
                            "protocolVersion": version,
                            "capabilities": {
                                "roots": {"listChanged": False},
                                "sampling": {},
                            },
                            "clientInfo": {
                                "name": "MCP Sandbox",
                                "version": "0.1.0",
                            },
                        },
                        initialize_phase=True,
                    )
                    self.protocol_version = result.get("protocolVersion", version)
                    self.server_info = result.get("serverInfo", {})
                    await self._notify("notifications/initialized", {})
                    self.initialized = True
                    self.last_start_duration_ms = int((perf_counter() - start) * 1000)
                    return
                except Exception as exc:
                    last_error = exc

            await self.stop()
            raise MCPError(
                f"Failed to initialize '{self.server.name}'. {last_error}"
            ) from last_error

    async def stop(self) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(MCPError("MCP session closed."))
        self._pending.clear()

        for task in (self._reader_task, self._stderr_task):
            if task:
                task.cancel()

        self._reader_task = None
        self._stderr_task = None
        self.initialized = False

        if self.process and self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()

        self.process = None

    async def list_tools(self) -> list[dict[str, Any]]:
        await self.ensure_started()
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            params = {"cursor": cursor} if cursor else None
            result = await self._request("tools/list", params)
            page = result.get("tools", [])
            tools.extend(page)
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        await self.ensure_started()
        return await self._request(
            "tools/call",
            {"name": name, "arguments": compact_jsonable(arguments)},
        )

    def debug_snapshot(self) -> dict[str, Any]:
        return {
            "protocol_version": self.protocol_version,
            "server_info": self.server_info,
            "stderr_tail": list(self.stderr_tail),
            "notifications": list(self.notification_tail),
            "start_duration_ms": self.last_start_duration_ms,
        }

    async def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            payload["params"] = params
        await self._send(payload)

    async def _spawn_process(self) -> None:
        try:
            self.process = await asyncio.create_subprocess_exec(
                self.server.command,
                *self.server.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.server.cwd or None,
                env={**os.environ, **self.server.env},
            )
        except FileNotFoundError as exc:
            raise MCPError(
                f"Command not found for server '{self.server.name}': {self.server.command}"
            ) from exc
        except OSError as exc:
            raise MCPError(
                f"Could not start server '{self.server.name}': {exc}"
            ) from exc

        self._reader_task = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(self._read_stderr())

    async def _request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        initialize_phase: bool = False,
    ) -> dict[str, Any]:
        if not self.process or self.process.returncode is not None:
            raise MCPError(f"Server '{self.server.name}' is not running.")

        self._request_id += 1
        request_id = str(self._request_id)
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[request_id] = future

        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
        }
        if params:
            payload["params"] = compact_jsonable(params)

        await self._send(payload)

        try:
            message = await asyncio.wait_for(
                future,
                timeout=max(self.server.timeout_seconds, 10.0)
                if initialize_phase
                else self.server.timeout_seconds,
            )
        finally:
            self._pending.pop(request_id, None)

        if "error" in message:
            error = message["error"]
            raise MCPError(
                f"MCP {method} error {error.get('code')}: {error.get('message')}"
            )

        return message.get("result", {})

    async def _send(self, payload: dict[str, Any]) -> None:
        if not self.process or not self.process.stdin:
            raise MCPError(f"Server '{self.server.name}' is not writable.")

        wire = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        async with self._write_lock:
            self.process.stdin.write(wire.encode("utf-8"))
            await self.process.stdin.drain()

    async def _read_stdout(self) -> None:
        assert self.process and self.process.stdout
        try:
            while line := await self.process.stdout.readline():
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except json.JSONDecodeError:
                    self.stderr_tail.append(f"[stdout parse error] {text}")
                    continue

                if "id" in message:
                    future = self._pending.get(str(message["id"]))
                    if future and not future.done():
                        future.set_result(message)
                else:
                    self.notification_tail.append(message)
        except asyncio.CancelledError:
            return
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(MCPError("MCP server disconnected."))

    async def _read_stderr(self) -> None:
        assert self.process and self.process.stderr
        try:
            while line := await self.process.stderr.readline():
                self.stderr_tail.append(line.decode("utf-8", errors="replace").rstrip())
        except asyncio.CancelledError:
            return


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
                exposed_name = safe_tool_name(server.alias or server.name, tool.get("name", "tool"), taken_names)
                bindings.append(
                    ToolBinding(
                        exposed_name=exposed_name,
                        raw_name=tool.get("name", exposed_name),
                        server=server,
                        description=tool.get("description", ""),
                        input_schema=tool.get("inputSchema", {"type": "object", "properties": {}}),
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
                exposed_name=safe_tool_name(server.alias or server.name, tool.get("name", "tool"), taken),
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
