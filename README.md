# MCP Sandbox

Standalone FastAPI app for demoing stdio MCP servers against a local OpenAI-compatible model endpoint such as `devstral2` on `vLLM`.

## What it does

- Stores local model settings: base URL, API key, model name, system prompt, temperature, token limits.
- Lets users add, edit, refresh, and delete stdio MCP server definitions.
- Aggregates MCP tools into OpenAI-style function tools for the model.
- Runs tool-calling chat turns and keeps the full call trace visible in the UI.
- Shows raw tool arguments, raw MCP output, server diagnostics, and model request/response payloads.

## Run it

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app:app --reload --port 8001
```

## MCP server fields

- `Name`: display label in the UI.
- `Alias`: namespace used when exposing tools to the model. The app prefixes tool names with this alias to avoid collisions.
- `Command`: executable to launch.
- `Args`: one argument per line.
- `CWD`: optional working directory for the process.
- `Env`: optional environment variables as `KEY=value`, one per line.

## Notes

- State is persisted in [`data/app_state.json`](./data/app_state.json) once the app runs.
- The backend stays intentionally small: FastAPI, `fastmcp` for stdio MCP transport, local JSON persistence, and a basic chat loop.
- The current implementation focuses on `stdio` MCP servers only, per your requirement.

## Included Mock Server

There is a tiny example stdio MCP server at [`examples/mock_mcp_server.py`](./examples/mock_mcp_server.py). You can register it in the UI with:

- `Command`: `python3`
- `Args`: `examples/mock_mcp_server.py`
- `Alias`: `mock`

That gives you a known-good tool catalog for smoke-testing the MCP flow before wiring in real servers.
