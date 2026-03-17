from __future__ import annotations

import json
from pathlib import Path
from threading import RLock
from uuid import uuid4

from .schemas import MCPServerConfig, MCPServerInput, ModelConfig
from .utils import slugify


class AppStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._model_config = ModelConfig()
        self._servers: list[MCPServerConfig] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            self._write()
            return

        with self.path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)

        self._model_config = ModelConfig.model_validate(raw.get("model_config", {}))
        self._servers = [
            MCPServerConfig.model_validate(item) for item in raw.get("servers", [])
        ]

    def _write(self) -> None:
        payload = {
            "model_config": self._model_config.model_dump(),
            "servers": [server.model_dump() for server in self._servers],
        }
        with self.path.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)

    def get_model_config(self) -> ModelConfig:
        with self._lock:
            return self._model_config.model_copy(deep=True)

    def save_model_config(self, config: ModelConfig) -> ModelConfig:
        with self._lock:
            self._model_config = config.model_copy(deep=True)
            self._write()
            return self._model_config.model_copy(deep=True)

    def list_servers(self) -> list[MCPServerConfig]:
        with self._lock:
            return [server.model_copy(deep=True) for server in self._servers]

    def get_server(self, server_id: str) -> MCPServerConfig | None:
        with self._lock:
            for server in self._servers:
                if server.id == server_id:
                    return server.model_copy(deep=True)
        return None

    def save_server(
        self, payload: MCPServerInput, server_id: str | None = None
    ) -> MCPServerConfig:
        with self._lock:
            alias = payload.alias or slugify(payload.name, "server")
            saved = MCPServerConfig(
                id=server_id or f"{slugify(payload.name, 'server')}-{uuid4().hex[:8]}",
                alias=alias,
                **payload.model_dump(exclude={"alias"}),
            )

            replaced = False
            for index, server in enumerate(self._servers):
                if server.id == saved.id:
                    self._servers[index] = saved
                    replaced = True
                    break

            if not replaced:
                self._servers.append(saved)

            self._servers.sort(key=lambda item: item.name.lower())
            self._write()
            return saved.model_copy(deep=True)

    def delete_server(self, server_id: str) -> None:
        with self._lock:
            self._servers = [server for server in self._servers if server.id != server_id]
            self._write()
