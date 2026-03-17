from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator


DEFAULT_SYSTEM_PROMPT = (
    "You are operating inside an MCP demo sandbox. Prefer available tools when "
    "they improve accuracy or help complete the user's request. Base your final "
    "answer on the returned tool output and be explicit about uncertainty."
)


class ModelConfig(BaseModel):
    base_url: str = Field(default="http://127.0.0.1:8000/v1")
    api_key: str = Field(default="")
    model: str = Field(default="devstral")
    system_prompt: str = Field(default=DEFAULT_SYSTEM_PROMPT)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(default=1200, ge=1, le=8192)
    timeout_seconds: float = Field(default=90.0, ge=1.0, le=600.0)

    @field_validator("base_url")
    @classmethod
    def normalize_base_url(cls, value: str) -> str:
        return value.strip().rstrip("/")

    @field_validator("model", "system_prompt")
    @classmethod
    def trim_text(cls, value: str) -> str:
        return value.strip()


class MCPServerInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    alias: str = Field(default="", max_length=40)
    command: str = Field(min_length=1)
    args: list[str] = Field(default_factory=list)
    cwd: str | None = Field(default=None)
    env: dict[str, str] = Field(default_factory=dict)
    enabled: bool = Field(default=True)
    timeout_seconds: float = Field(default=30.0, ge=1.0, le=300.0)

    @field_validator("name", "alias", "command")
    @classmethod
    def strip_fields(cls, value: str) -> str:
        return value.strip()

    @field_validator("args")
    @classmethod
    def normalize_args(cls, value: list[str]) -> list[str]:
        return [item.strip() for item in value if item.strip()]

    @field_validator("env")
    @classmethod
    def normalize_env(cls, value: dict[str, str]) -> dict[str, str]:
        return {str(key).strip(): str(item) for key, item in value.items() if str(key).strip()}


class MCPServerConfig(MCPServerInput):
    id: str


class ToolCatalogItem(BaseModel):
    exposed_name: str
    raw_name: str
    server_id: str
    server_name: str
    server_alias: str
    description: str = Field(default="")
    input_schema: dict[str, Any] = Field(default_factory=dict)


class ServerIssue(BaseModel):
    server_id: str
    server_name: str
    error: str


class TraceEvent(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex)
    kind: str
    title: str
    summary: str = Field(default="")
    payload: Any = Field(default=None)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ConversationMessage(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str = Field(default="")


class ChatTurnRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=20000)


class ChatTurnResponse(BaseModel):
    conversation_id: str
    assistant_message: ConversationMessage
    trace: list[TraceEvent] = Field(default_factory=list)
    tools: list[ToolCatalogItem] = Field(default_factory=list)
    issues: list[ServerIssue] = Field(default_factory=list)


class AppStateResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    model_settings: ModelConfig = Field(alias="model_config")
    servers: list[MCPServerConfig] = Field(default_factory=list)
    tools: list[ToolCatalogItem] = Field(default_factory=list)
    issues: list[ServerIssue] = Field(default_factory=list)


class ServerRefreshResponse(BaseModel):
    server: MCPServerConfig
    tools: list[ToolCatalogItem] = Field(default_factory=list)
    issue: ServerIssue | None = Field(default=None)
