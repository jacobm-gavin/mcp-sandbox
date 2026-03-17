from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from mcp_sandbox.chat import run_chat_turn
from mcp_sandbox.llm import OpenAICompatError, OpenAICompatClient
from mcp_sandbox.mcp import MCPRegistry
from mcp_sandbox.schemas import (
    AppStateResponse,
    ChatTurnRequest,
    ChatTurnResponse,
    MCPServerConfig,
    MCPServerInput,
    ModelConfig,
    ServerRefreshResponse,
)
from mcp_sandbox.sessions import ConversationManager
from mcp_sandbox.store import AppStore


BASE_DIR = Path(__file__).resolve().parent
DATA_PATH = BASE_DIR / "data" / "app_state.json"


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.store = AppStore(DATA_PATH)
    app.state.registry = MCPRegistry()
    app.state.conversations = ConversationManager()
    app.state.llm_client = OpenAICompatClient()
    yield
    await app.state.registry.shutdown()


app = FastAPI(title="MCP Sandbox", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=BASE_DIR / "assets"), name="assets")


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(BASE_DIR / "index.html")


@app.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/state", response_model=AppStateResponse)
async def get_state(request: Request) -> AppStateResponse:
    store: AppStore = request.app.state.store
    registry: MCPRegistry = request.app.state.registry
    servers = store.list_servers()
    tools, issues = await registry.discover_tools(servers)
    return AppStateResponse(
        model_settings=store.get_model_config(),
        servers=servers,
        tools=[tool.to_catalog_item() for tool in tools],
        issues=issues,
    )


@app.put("/api/model", response_model=ModelConfig)
async def save_model_config(payload: ModelConfig, request: Request) -> ModelConfig:
    store: AppStore = request.app.state.store
    return store.save_model_config(payload)


@app.post("/api/servers", response_model=MCPServerConfig)
async def create_server(payload: MCPServerInput, request: Request) -> MCPServerConfig:
    store: AppStore = request.app.state.store
    saved = store.save_server(payload)
    return saved


@app.put("/api/servers/{server_id}", response_model=MCPServerConfig)
async def update_server(
    server_id: str, payload: MCPServerInput, request: Request
) -> MCPServerConfig:
    store: AppStore = request.app.state.store
    registry: MCPRegistry = request.app.state.registry

    if not store.get_server(server_id):
        raise HTTPException(status_code=404, detail="Server not found.")

    saved = store.save_server(payload, server_id=server_id)
    await registry.invalidate(server_id)
    return saved


@app.delete("/api/servers/{server_id}", status_code=204)
async def delete_server(server_id: str, request: Request) -> Response:
    store: AppStore = request.app.state.store
    registry: MCPRegistry = request.app.state.registry

    if not store.get_server(server_id):
        raise HTTPException(status_code=404, detail="Server not found.")

    store.delete_server(server_id)
    await registry.invalidate(server_id)
    return Response(status_code=204)


@app.post("/api/servers/{server_id}/refresh", response_model=ServerRefreshResponse)
async def refresh_server(server_id: str, request: Request) -> ServerRefreshResponse:
    store: AppStore = request.app.state.store
    registry: MCPRegistry = request.app.state.registry
    server = store.get_server(server_id)

    if not server:
        raise HTTPException(status_code=404, detail="Server not found.")

    await registry.invalidate(server_id)
    tools, issue = await registry.refresh_server(server)
    return ServerRefreshResponse(
        server=server,
        tools=[tool.to_catalog_item() for tool in tools],
        issue=issue,
    )


@app.post("/api/chat", response_model=ChatTurnResponse)
async def chat(payload: ChatTurnRequest, request: Request) -> ChatTurnResponse:
    store: AppStore = request.app.state.store
    registry: MCPRegistry = request.app.state.registry
    conversations: ConversationManager = request.app.state.conversations
    llm_client: OpenAICompatClient = request.app.state.llm_client

    history = await conversations.get(payload.conversation_id)

    try:
        result = await run_chat_turn(
            history=history,
            user_message=payload.message,
            config=store.get_model_config(),
            servers=store.list_servers(),
            registry=registry,
            llm_client=llm_client,
        )
    except OpenAICompatError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    await conversations.save(payload.conversation_id, result.updated_messages)
    return ChatTurnResponse(
        conversation_id=payload.conversation_id,
        assistant_message=result.assistant_message,
        trace=result.trace,
        tools=result.tools,
        issues=result.issues,
    )


@app.delete("/api/conversations/{conversation_id}", status_code=204)
async def clear_conversation(conversation_id: str, request: Request) -> Response:
    conversations: ConversationManager = request.app.state.conversations
    await conversations.clear(conversation_id)
    return Response(status_code=204)
