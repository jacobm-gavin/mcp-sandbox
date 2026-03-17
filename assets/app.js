const state = {
  modelConfig: null,
  servers: [],
  tools: [],
  issues: [],
  messages: [],
  traceTurns: [],
  conversationId: crypto.randomUUID(),
  busy: false,
};

const refs = {
  endpointChip: document.querySelector("#endpoint-chip"),
  modelChip: document.querySelector("#model-chip"),
  modelForm: document.querySelector("#model-form"),
  serverList: document.querySelector("#server-list"),
  addServerBtn: document.querySelector("#add-server-btn"),
  dialog: document.querySelector("#server-dialog"),
  serverForm: document.querySelector("#server-form"),
  closeDialogBtn: document.querySelector("#close-dialog-btn"),
  dialogTitle: document.querySelector("#dialog-title"),
  toolCatalog: document.querySelector("#tool-catalog"),
  chatLog: document.querySelector("#chat-log"),
  traceLog: document.querySelector("#trace-log"),
  issueList: document.querySelector("#issue-list"),
  composerForm: document.querySelector("#composer-form"),
  promptInput: document.querySelector("#prompt-input"),
  composerStatus: document.querySelector("#composer-status"),
  sendBtn: document.querySelector("#send-btn"),
  newConversationBtn: document.querySelector("#new-conversation-btn"),
};

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });

  if (response.status === 204) {
    return null;
  }

  const text = await response.text();
  let data = null;

  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }

  if (!response.ok) {
    const detail = data?.detail || `Request failed with status ${response.status}`;
    throw new Error(detail);
  }

  return data;
}

function setStatus(message) {
  refs.composerStatus.textContent = message;
}

function toLines(values) {
  return (values || []).join("\n");
}

function envToLines(env) {
  return Object.entries(env || {})
    .map(([key, value]) => `${key}=${value}`)
    .join("\n");
}

function parseLines(value) {
  return value
    .split("\n")
    .map((item) => item.trim())
    .filter(Boolean);
}

function parseEnv(value) {
  const env = {};
  for (const line of parseLines(value)) {
    const [key, ...rest] = line.split("=");
    env[key.trim()] = rest.join("=").trim();
  }
  return env;
}

function prettyJson(value) {
  return JSON.stringify(value ?? null, null, 2);
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function renderModel() {
  if (!state.modelConfig) {
    return;
  }

  refs.endpointChip.textContent = state.modelConfig.base_url;
  refs.modelChip.textContent = state.modelConfig.model;

  refs.modelForm.base_url.value = state.modelConfig.base_url;
  refs.modelForm.api_key.value = state.modelConfig.api_key;
  refs.modelForm.model.value = state.modelConfig.model;
  refs.modelForm.temperature.value = state.modelConfig.temperature;
  refs.modelForm.max_tokens.value = state.modelConfig.max_tokens;
  refs.modelForm.timeout_seconds.value = state.modelConfig.timeout_seconds;
  refs.modelForm.system_prompt.value = state.modelConfig.system_prompt;
}

function renderServers() {
  if (!state.servers.length) {
    refs.serverList.innerHTML = `<div class="placeholder">No MCP servers yet. Add one to expose tools to the model.</div>`;
    return;
  }

  refs.serverList.innerHTML = state.servers
    .map((server) => {
      const serverTools = state.tools.filter((tool) => tool.server_id === server.id);
      return `
        <article class="server-card">
          <header>
            <div>
              <h3>${escapeHtml(server.name)}</h3>
              <div class="meta-row">
                <span class="meta-pill">${escapeHtml(server.alias)}</span>
                <span class="meta-pill ${server.enabled ? "enabled" : "disabled"}">${server.enabled ? "Enabled" : "Disabled"}</span>
                <span class="meta-pill">${serverTools.length} tool${serverTools.length === 1 ? "" : "s"}</span>
              </div>
            </div>
          </header>
          <div class="meta-row">
            <span class="meta-pill">${escapeHtml(server.command)}</span>
            ${server.cwd ? `<span class="meta-pill">${escapeHtml(server.cwd)}</span>` : ""}
          </div>
          <div class="server-actions">
            <button class="ghost small" type="button" data-action="edit" data-server-id="${server.id}">Edit</button>
            <button class="ghost small" type="button" data-action="refresh" data-server-id="${server.id}">Refresh</button>
            <button class="ghost small" type="button" data-action="delete" data-server-id="${server.id}">Delete</button>
          </div>
        </article>
      `;
    })
    .join("");
}

function renderTools() {
  if (!state.tools.length) {
    refs.toolCatalog.innerHTML = `<div class="placeholder">No tools exposed yet. Configure and refresh an enabled stdio MCP server.</div>`;
    return;
  }

  const grouped = new Map();
  for (const tool of state.tools) {
    const key = tool.server_id;
    if (!grouped.has(key)) {
      grouped.set(key, { label: tool.server_name, alias: tool.server_alias, items: [] });
    }
    grouped.get(key).items.push(tool);
  }

  refs.toolCatalog.innerHTML = Array.from(grouped.values())
    .map(
      (group) => `
        <section class="tool-group">
          <h4>${escapeHtml(group.label)} <span class="muted">(${escapeHtml(group.alias)})</span></h4>
          <div class="tool-meta">
            ${group.items
              .map(
                (tool) => `
                  <span class="tool-pill">
                    <strong>${escapeHtml(tool.exposed_name)}</strong>
                  </span>
                `
              )
              .join("")}
          </div>
        </section>
      `
    )
    .join("");
}

function renderMessages() {
  if (!state.messages.length) {
    refs.chatLog.innerHTML = `<div class="placeholder">Start a conversation. The assistant will call MCP tools through your local model when the model decides they are useful.</div>`;
    return;
  }

  refs.chatLog.innerHTML = state.messages
    .map(
      (message) => `
        <article class="message ${message.role}">
          <header>
            <h3>${message.role === "user" ? "You" : "Assistant"}</h3>
          </header>
          <div class="message-body">${escapeHtml(message.content)}</div>
        </article>
      `
    )
    .join("");

  refs.chatLog.scrollTop = refs.chatLog.scrollHeight;
}

function renderIssues() {
  if (!state.issues.length) {
    refs.issueList.innerHTML = "";
    return;
  }

  refs.issueList.innerHTML = state.issues
    .map(
      (issue) => `
        <article class="issue-card">
          <strong>${escapeHtml(issue.server_name)}</strong>
          <p class="muted">${escapeHtml(issue.error)}</p>
        </article>
      `
    )
    .join("");
}

function renderTrace() {
  if (!state.traceTurns.length) {
    refs.traceLog.innerHTML = `<div class="placeholder">Trace events appear here after each model turn, including model payloads, tool arguments, raw MCP outputs, and diagnostics.</div>`;
    return;
  }

  refs.traceLog.innerHTML = state.traceTurns
    .map(
      (turn) => `
        <section class="trace-turn">
          <article class="trace-card">
            <header>
              <div>
                <h3>${escapeHtml(turn.title)}</h3>
                <p class="muted">${escapeHtml(turn.subtitle)}</p>
              </div>
            </header>
          </article>
          ${turn.events
            .map(
              (event) => `
                <article class="trace-card">
                  <header>
                    <div>
                      <h3>${escapeHtml(event.title)}</h3>
                      <p class="muted">${escapeHtml(event.summary || "")}</p>
                    </div>
                    <span class="trace-kind">${escapeHtml(event.kind)}</span>
                  </header>
                  <details>
                    <summary>Show payload</summary>
                    <pre>${escapeHtml(prettyJson(event.payload))}</pre>
                  </details>
                </article>
              `
            )
            .join("")}
        </section>
      `
    )
    .join("");
}

function renderAll() {
  renderModel();
  renderServers();
  renderTools();
  renderMessages();
  renderTrace();
  renderIssues();
}

async function loadState() {
  const data = await api("/api/state");
  state.modelConfig = data.model_config;
  state.servers = data.servers;
  state.tools = data.tools;
  state.issues = data.issues;
  renderAll();
}

function openServerDialog(server = null) {
  refs.serverForm.reset();
  document.querySelector("#server-id").value = server?.id || "";
  document.querySelector("#server-name").value = server?.name || "";
  document.querySelector("#server-alias").value = server?.alias || "";
  document.querySelector("#server-command").value = server?.command || "";
  document.querySelector("#server-args").value = toLines(server?.args);
  document.querySelector("#server-cwd").value = server?.cwd || "";
  document.querySelector("#server-env").value = envToLines(server?.env);
  document.querySelector("#server-timeout").value = server?.timeout_seconds || 30;
  document.querySelector("#server-enabled").checked = server?.enabled ?? true;
  refs.dialogTitle.textContent = server ? "Edit MCP Server" : "Add MCP Server";
  refs.dialog.showModal();
}

function closeServerDialog() {
  refs.dialog.close();
}

async function saveServer(event) {
  event.preventDefault();

  const serverId = document.querySelector("#server-id").value;
  const payload = {
    name: document.querySelector("#server-name").value.trim(),
    alias: document.querySelector("#server-alias").value.trim(),
    command: document.querySelector("#server-command").value.trim(),
    args: parseLines(document.querySelector("#server-args").value),
    cwd: document.querySelector("#server-cwd").value.trim() || null,
    env: parseEnv(document.querySelector("#server-env").value),
    enabled: document.querySelector("#server-enabled").checked,
    timeout_seconds: Number(document.querySelector("#server-timeout").value),
  };

  if (!payload.name || !payload.command) {
    return;
  }

  const path = serverId ? `/api/servers/${serverId}` : "/api/servers";
  const method = serverId ? "PUT" : "POST";
  await api(path, {
    method,
    body: JSON.stringify(payload),
  });

  closeServerDialog();
  await loadState();
}

async function handleServerActions(event) {
  const target = event.target.closest("button[data-action]");
  if (!target) {
    return;
  }

  const serverId = target.dataset.serverId;
  const action = target.dataset.action;
  const server = state.servers.find((item) => item.id === serverId);
  if (!server) {
    return;
  }

  if (action === "edit") {
    openServerDialog(server);
    return;
  }

  if (action === "refresh") {
    setStatus(`Refreshing ${server.name}...`);
    await api(`/api/servers/${serverId}/refresh`, { method: "POST" });
    await loadState();
    setStatus(`Refreshed ${server.name}.`);
    return;
  }

  if (action === "delete") {
    await api(`/api/servers/${serverId}`, { method: "DELETE" });
    await loadState();
    setStatus(`Deleted ${server.name}.`);
  }
}

async function saveModel(event) {
  event.preventDefault();

  const payload = {
    base_url: refs.modelForm.base_url.value.trim(),
    api_key: refs.modelForm.api_key.value,
    model: refs.modelForm.model.value.trim(),
    temperature: Number(refs.modelForm.temperature.value),
    max_tokens: Number(refs.modelForm.max_tokens.value),
    timeout_seconds: Number(refs.modelForm.timeout_seconds.value),
    system_prompt: refs.modelForm.system_prompt.value,
  };

  state.modelConfig = await api("/api/model", {
    method: "PUT",
    body: JSON.stringify(payload),
  });

  renderModel();
  setStatus("Model settings saved.");
}

async function sendPrompt(event) {
  event.preventDefault();
  if (state.busy) {
    return;
  }

  const message = refs.promptInput.value.trim();
  if (!message) {
    return;
  }

  state.busy = true;
  refs.sendBtn.disabled = true;
  refs.promptInput.disabled = true;
  setStatus("Running model turn...");

  state.messages.push({ role: "user", content: message });
  refs.promptInput.value = "";
  renderMessages();

  try {
    const data = await api("/api/chat", {
      method: "POST",
      body: JSON.stringify({
        conversation_id: state.conversationId,
        message,
      }),
    });

    state.messages.push({
      role: data.assistant_message.role,
      content: data.assistant_message.content,
    });
    state.tools = data.tools;
    state.issues = data.issues;
    state.traceTurns.unshift({
      id: crypto.randomUUID(),
      title: `Turn ${state.traceTurns.length + 1}`,
      subtitle: message,
      events: data.trace,
    });
    setStatus("Turn complete.");
    renderAll();
  } catch (error) {
    state.messages.push({
      role: "assistant",
      content: `Request failed: ${error.message}`,
    });
    renderMessages();
    setStatus("Turn failed.");
  } finally {
    state.busy = false;
    refs.sendBtn.disabled = false;
    refs.promptInput.disabled = false;
    refs.promptInput.focus();
  }
}

async function resetConversation() {
  await api(`/api/conversations/${state.conversationId}`, { method: "DELETE" });
  state.conversationId = crypto.randomUUID();
  state.messages = [];
  state.traceTurns = [];
  renderMessages();
  renderTrace();
  setStatus("Started a fresh conversation.");
}

function wireEvents() {
  refs.modelForm.addEventListener("submit", saveModel);
  refs.addServerBtn.addEventListener("click", () => openServerDialog());
  refs.closeDialogBtn.addEventListener("click", closeServerDialog);
  refs.serverForm.addEventListener("submit", saveServer);
  refs.serverList.addEventListener("click", (event) => {
    handleServerActions(event).catch((error) => setStatus(error.message));
  });
  refs.composerForm.addEventListener("submit", (event) => {
    sendPrompt(event).catch((error) => setStatus(error.message));
  });
  refs.newConversationBtn.addEventListener("click", () => {
    resetConversation().catch((error) => setStatus(error.message));
  });
}

async function init() {
  wireEvents();
  setStatus("Loading app state...");
  await loadState();
  setStatus("Ready");
}

init().catch((error) => {
  setStatus(error.message);
});
