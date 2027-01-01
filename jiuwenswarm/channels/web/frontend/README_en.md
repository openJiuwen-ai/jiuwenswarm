# OpenJiuwen Web Frontend

AI coding assistant web UI built with React + TypeScript + Tailwind CSS, with design inspired by JiuwenSwarm.

## Features

### Implemented

#### Agent selection for existing enterprise conversations

When the original Agent is unavailable or a link matches multiple Agents, the page explains why you need to choose an Agent. Search by name or use the mouse wheel or Tab key to browse all available options. Clear the search to restore the full list. Switching between Chinese and English keeps your search text, and the selected language persists across reloads.

#### Plugin trajectory selection

The SwarmSkill right panel can request trajectory selection for the current session. Pending selection is cancelled when diagnosis is unavailable or the session changes. The host grants bridge access; other plugins have it disabled by default. Under an opaque-origin sandbox, the plugin must provide its page token and a dedicated reply port, so the companion plugin communication script must also be updated.

#### 🎬 Design
- **Workflow canvas**: user prompt → Brief → Storyboard → character and scene specs →
  R2V clips → compose, with per-node editing and re-runs
- **Agents**: one Director, plus leaf DeepAgents per node
- **Docs**: [`docs/en/Design.md`](../../../../docs/en/Design.md)

#### 💬 Chat
- **Real-time conversation**: WebSocket bidirectional communication with streaming output
- **Markdown rendering**: Code highlighting, lists, links, etc.
- **Thinking indicator**: Animated indicator while the AI is thinking
- **Message history**: User and assistant conversation history

#### 🛠 Tool Calls
- **Tool execution display**: Shows tool names and parameters invoked by the AI
- **Execution results**: Success/failure status and return values
- **Available tools list**: Right panel lists currently available tools

#### 📋 Task Management
- **Todo list**: Displays tasks created by the AI
- **Status grouping**: Grouped by in progress, pending, completed
- **Live updates**: Task status changes sync in real time

#### Right panel pages

- Tasks, team or subagents, artifacts, review, browser, and plugin pages share one row of tabs.
- The browser tab keeps its original close button; closing hides it and persists the state per session. Plugin tabs have no host close button and are removed by the plugin through `clear`.
- Iframe pages fit the panel by default. Select Desktop width to use a width of at least 1280px with horizontal scrolling at the bottom of narrow panels. Reload and open-original-URL actions are available; loading longer than 15 seconds shows a notice without interrupting the page.
- Focused validation: `npm run test:panel-pages`.

#### 📂 Session Management
- **Personal edition permissions** use WebSocket by default. On deployments that provide HTTP session APIs, HTTP users can choose permissions when starting a session. Existing sessions show a read-only selector.
- **Session list**: Sidebar shows past sessions
- **Switch sessions**: Click to switch between sessions
- **Delete session**: Hover to show delete button
- **Session persistence**: Last session restored on page refresh

#### ⚙️ Mode Switching
- **BUILD mode**: Default coding mode
- **PLAN mode**: Planning mode
- **REVIEW mode**: Review mode

#### 🎨 Theme
- **Light theme**: Default, blue accent
- **Dark theme**: Dark background, optimized blue visibility
- **System follow**: Optional system theme sync

#### ⏯ Flow Control
- **Pause/Resume**: Pause and resume AI processing
- **Interrupt**: Stop current task, optionally with new instructions

#### 🎤 Voice
- **Voice input**: Click mic button for speech input (STT)
- **Voice read-out**: Hover on AI reply to show read-aloud button (TTS)
- **Barge-in**: Interrupt AI while speaking

## Tech Stack

- **Framework**: React 18 + TypeScript
- **Styling**: Tailwind CSS + CSS Variables
- **State**: Zustand
- **Build**: Vite
- **Communication**: WebSocket + REST API

## Quick Start

### Requirements

- Node.js 18+
- npm or pnpm

### Install Dependencies

```bash
cd jiuwenswarm/channels/web/frontend
npm install
```

### Configure Backend URL

Edit the proxy in `vite.config.ts`:

```typescript
proxy: {
  '/api': {
    target: 'http://127.0.0.1:19000',  // Your backend URL
    changeOrigin: true,
  },
  '/ws': {
    target: 'http://127.0.0.1:19000',  // Your backend URL
    ws: true,
    changeOrigin: true,
  },
}
```

### Start Dev Server

```bash
npm run dev
```

Open http://localhost:5173

### Start Backend

The backend is orchestrated by `jiuwenswarm-app` (AgentServer + Gateway). The Gateway serves `/api` and `/ws` on `WEB_PORT` (default `19000`), which is the backend target used by the vite proxy above.

```bash
# Run from the repository root (do not cd into the jiuwenswarm subdirectory)
uv run jiuwenswarm-app
```

For WebUI plugin development, run `uv run jiuwenswarm-app` at the repository root and `npm run dev`
in a second terminal in the frontend directory. For a custom workspace, set the same
`JIUWENSWARM_DATA_DIR` or `JIUWENSWARM_HOME` in both terminals.

Vite starts a Python process on a dynamically assigned port on `127.0.0.1` for `/webui/current.json`,
`/webui/releases/...`, and `/extension-splash/hint`. On each visit or reload, Vite embeds the Web server's current startup
descriptor in the main HTML. An enabled plugin can set `appearance.identity.splash` in its manifest to display a waiting
screen before React loads. A reload in the same tab can show this screen again without replaying the separate
`application.splash` intro. The page loads ordinary plugins after initial configuration and checks for changes
after plugin actions and workspace page changes. Vite stops the
process when it restarts or exits. To use an existing local Web server, set `WORKSWARM_WEB_ACCESS_PORT`
before starting Vite to forward these requests to that port. If the managed process exits unexpectedly,
these requests return HTTP 503. Restart Vite to start a new resource process.

## Backend API Requirements

The frontend expects the following backend APIs:

### REST API

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/config` | GET | Get service config (provider, model, etc.) |
| `/api/sessions` | GET | Get session list |
| `/api/sessions/:id` | DELETE | Delete session |

### WebSocket

Endpoint: `/ws`

Notes:
- The frontend uses a single WS endpoint for RPC (`req` / `res` / `event`)
- `session_id` is sent in the request body as `params.session_id`, not in the URL path
- `provider` is determined by backend config by default; pass via query only when overriding

#### Client → Server

Unified request frame (example):

```json
{
  "type": "req",
  "id": "req_xxx",
  "method": "chat.send",
  "params": {
    "session_id": "sess_xxx",
    "content": "hello"
  }
}
```

Common `method` values:

| method | Description |
|--------|-------------|
| `chat.send` | Send chat message |
| `chat.interrupt` | Interrupt/pause task |
| `chat.resume` | Resume task |
| `chat.user_answer` | Submit user Q&A result |
| `session.list` | Get session list |
| `config.get` | Get service config |

#### Server → Client

Response frame (`res`):

```json
{
  "type": "res",
  "id": "req_xxx",
  "ok": true,
  "payload": {}
}
```

Event frame (`event`):

```json
{
  "type": "event",
  "event": "chat.delta",
  "payload": {
    "session_id": "sess_xxx"
  }
}
```

Common events:
- `connection.ack`
- `chat.delta`
- `chat.final`
- `chat.tool_call`
- `chat.tool_result`
- `todo.updated`
- `chat.processing_status`
- `chat.interrupt_result`
- `chat.subtask_update`
- `chat.ask_user_question`

## Dev Mode WS Logging

When running `npm run dev`, the frontend writes `/ws` requests and responses to a local log file for debugging:

- Log file: `~/.jiuwenswarm/logs/channel/web/ws-dev.log`
- One JSON object per line (JSONL)
- Directions:
  - `payload.direction = "outgoing"`: Frontend `req` messages
  - `payload.direction = "incoming"`: Backend `res` / `event` messages
  - `payload.direction = "lifecycle"`: Connection lifecycle (open/error/close)

Example:

```json
{"ts":"2026-02-12T08:10:05.120Z","payload":{"direction":"outgoing","messageType":"req","data":{"type":"req","id":"req_xxx","method":"chat.send","params":{"session_id":"sess_001","content":"你好"}},"at":"2026-02-12T08:10:05.119Z"}}
{"ts":"2026-02-12T08:10:05.150Z","payload":{"direction":"incoming","messageType":"res","data":{"type":"res","id":"req_xxx","ok":true,"payload":{"accepted":true}},"at":"2026-02-12T08:10:05.149Z"}}
{"ts":"2026-02-12T08:10:05.300Z","payload":{"direction":"incoming","messageType":"event","data":{"type":"event","event":"chat.delta","payload":{"session_id":"sess_001","content":"..."}},"at":"2026-02-12T08:10:05.299Z"}}
```

If you only see `lifecycle error/close (code=1006)`, the backend is likely not running or the WS port is unreachable.

## Project Structure

```
jiuwenswarm/channels/web/frontend/
├── public/
│   └── logo.png           # App logo
├── src/
│   ├── components/
│   │   ├── ChatPanel/     # Chat panel
│   │   ├── SessionSidebar/# Session sidebar
│   │   ├── StatusBar/     # Status bar
│   │   ├── TodoList/      # Todo list
│   │   └── ToolPanel/     # Tool panel
│   ├── hooks/
│   │   └── useWebSocket.ts# WebSocket hook
│   ├── stores/
│   │   ├── chatStore.ts   # Chat state
│   │   ├── sessionStore.ts# Session state
│   │   └── todoStore.ts   # Todo state
│   ├── types/             # TypeScript types
│   ├── utils/             # Utilities
│   ├── App.tsx            # Main app
│   ├── index.css          # Global styles + CSS variables
│   └── main.tsx           # Entry
├── index.html
├── tailwind.config.js
├── vite.config.ts
└── package.json
```

## Customization

### Branding

1. Replace `public/logo.svg`
2. Change `<title>` in `index.html`
3. Change brand text in `src/App.tsx`

### Theme Colors

Edit CSS variables in `src/index.css`:

```css
:root {
  --accent: #60a5fa;        /* Dark mode accent */
  --accent-hover: #93c5fd;  /* Hover */
}

:root[data-theme="light"] {
  --accent: #2563eb;        /* Light mode accent */
  --accent-hover: #3b82f6;  /* Hover */
}
```

## Plugin WebUI icon whitelist

The only hand-maintained file is [src/features/webui/icons/whitelist.json](src/features/webui/icons/whitelist.json).
Its repository path is `jiuwenswarm/channels/web/frontend/src/features/webui/icons/whitelist.json`.
Button and Dropdown share roughly 100 Lucide icons; the file defines the current list. `refresh` remains an alias for `refresh-cw`.
For example, a plugin can declare `{"label": "Search", "icon": "search"}`. Omitting icon keeps a text button.

Add entries to `icons`, mapping a protocol name to an installed Lucide React export, such as
`"file-text": "FileText"`. Add legacy names to `aliases`, mapping each alias to an existing icon name.
The host controls size and theme colors; the whitelist does not accept SVG, CSS, or component code.

Run `npm run generate:webui-icons` in the frontend directory to update the static imports in
`src/features/webui/icons/registry.generated.ts` and the backend list at
`jiuwenswarm/extensions_v2/webui/icon_whitelist_generated.py`. Commit these generated files with the whitelist;
do not edit them manually. Dev, build, component tests, and contract tests generate them automatically before starting.
Restart an active dev server after editing the whitelist. Run `npm run check:webui-icons` to detect invalid exports,
aliases, or stale generated files. Static imports retain only whitelisted icons; the backend needs neither Node nor
frontend sources at runtime. See the [component specification](src/features/webui/docs/specs/S_01_components.md).

## Plugin WebUI component API

Select can bind `ui.change` to receive the entire selection, including deselection and clearing; select/search/clear remain independent.
Prefer small/medium/large sizes; sm/md/lg remain aliases. Switch/Card support small/medium only; Avatar also accepts default and numbers.
Text.max_lines must be a positive integer; omit it for unlimited lines (remove legacy 0 values). Explicit tone overrides variant.
Text primary/danger/ghost and Button.secondary use distinct theme styles.
Dropdown requires exactly one trigger source: icon or nonempty children. Supplying both or neither rejects the tree.
`application.menu.main` supports native component trees and host page scrolling. See the [component specification](src/features/webui/docs/specs/S_01_components.md).

## License

MIT

### Group chats

Open **Chat** in the left navigation rail. The persistent sidebar lists pinned and other conversations.
Use **Start group chat** to select installed experts or teams, including while another conversation is open.
Pin and unpin actions reuse the shared session pin API.
The workspace supports public messages, explicit mentions, discussions/task assignments, execution progress,
file links, adding members, and editing group details. Task cards use backend events and snapshots rather
than inferring progress from message text.

`/groups` and `/groups/<group_id>` support direct access and reload recovery. Failed sends preserve the
draft and message ID; the composer clears only after `team.group_message.accepted`. Member removal,
clearing history, and speaking-mode controls are not exposed until backend APIs support them.
Deleting a group uses `group.delete` to clean up its associated runtime resources.

Run `npm run test:group-chat` to verify deduplication, member IDs, result correlation, and transport contracts.


Group chats reuse the existing `ask_user` prompt above the composer. Answers use `chat.send` with
`source=ask_user_interrupt`, `request_id`, and `answers` to resume the original owner without starting a new task.
`group.get.pending_questions` restores unanswered prompts after browser reload; questions and answers are stored
in the group session's `questions.json`. A stopped owner process cannot receive an answer in its old model instance.
Execution cards show compact task names, real subtask titles, owners, and state counts, without internal instructions
or inferred percentages.
