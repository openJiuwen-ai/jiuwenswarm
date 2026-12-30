# Configuration Information

JiuwenSwarm configuration serves as the foundational setup for your interactions with the agent. Proper configuration allows you to connect to various model services, enable multimodal capabilities, integrate third-party services, and adjust system behavior parameters.

This document details each configuration option in the JiuwenSwarm frontend panel to help you get started quickly and fully leverage the system's capabilities.

---

## 1. Configuration Entry

In the non-enterprise edition, the model setup guide opens automatically after the first successful configuration read when `setup_guide_enabled` is enabled (the default). Clicking **Skip** or **Got it** saves the disabled state so the guide does not open automatically on later visits.

Click **More** → **Configuration** in the left navigation bar to view and edit settings for models, third-party services, free search, and more. Click **Save** after changes; whether you need to wait for services to become ready depends on your deployment.

![Configuration Panel](../assets/images/current-ui-en/07-Configuration-Model-Tab.png)

The configuration panel is organized into three tabs:

- **Model**: Default chat model, video/audio/vision models, Embedding configuration (see [2. Model Configuration](#2-model-configuration))
- **Security**: Tool security guardrails, sensitive-info filtering (see [7. Tool Security Guardrails](#7-tool-security-guardrails))
- **Other**: Third-party services, self-evolution, context compression, skill symphony, etc.

> 💡 **Tip**: Model configuration (`api_base`, `api_key`, `model`, `model_provider`) is required; all other configurations are optional.

### Default request timeout for User Web

HTTP and WebSocket requests default to 60 seconds. Set `WEB_REQUEST_TIMEOUT_SECONDS=90` in the deployment tool’s `.env.custom` or in the Web server environment. Redeploy Web and refresh the page. Valid values are integers from 1 to 2147483 in seconds. Missing, blank, or invalid values fall back to 60 seconds.

A timeout specified by an individual request takes precedence. For ordinary HTTP chat requests, the timer stops when the SSE response headers arrive. Streaming can continue beyond 60 seconds. This setting leaves WebSocket connection, proxy, and model timeouts unchanged.

### Project instructions

Place `AGENTS.md` in the project directory or in the working directory assigned to the agent. JiuwenSwarm's native runtimes load the closest file within the bound workspace. Small edits append only the changed ranges. Long files and larger changes provide a revision and section index, with a bounded reader for the current revision. When context is compacted or the revision budget is spent, the active instructions are rebuilt from the workspace file. Existing Code instruction and project-memory files retain their own behavior.

---

## 2. Model Configuration

To configure your own model, obtain an API key from your model provider.

If your deployment offers free models with HUAWEI ID, open **Settings → Models → HUAWEI ID** to copy your OpenID for a quota adjustment. When your free credits run out, chat tells you to switch to a configured model. The message includes the next refresh time or cadence when the quota service provides it. If the free model endpoint rejects the request with HTTP 405, switch models or contact support.

### 2.1 Supported Model Types

JiuwenSwarm supports multiple model types to meet diverse scenario requirements:

| Model Type       | Purpose                                                                 | Capability Requirements                                                                 | Required |
| ---------------- | ----------------------------------------------------------------------- | ---------------------------------------------------------------------------------------- | -------- |
| **Default Model** | Core dialogue model; handles text chat, task planning, tool calling, etc | Must support **Function Calling** and multi-turn dialogue                                 | ✅ Yes    |
| **Video Model**   | Video understanding and analysis; supports video Q&A, scene detection    | Must support **video understanding** and process video input                             | ⭕ No     |
| **Audio Model**   | Speech recognition and processing; supports ASR, audio content analysis   | Must support **speech recognition / audio understanding**                                 | ⭕ No     |
| **Vision Model**  | Image understanding and analysis; supports image Q&A, OCR, captioning    | Must support **image understanding** and process image input                              | ⭕ No     |
| **Image Generation Model** | Generate images from text descriptions; supports AI painting, image creation | Must support **image generation** and create images from text | ⭕ No     |

> 💡 **Tip**: The default model is essential for system operation and must be configured correctly. Video, audio, vision, and image generation models are optional; configure them only when multimodal capabilities are needed. The image generation model is not shown in the frontend configuration panel yet; configure it via the main config (`models.image_gen`) or environment variables (`IMAGE_GEN_API_BASE`, etc.).

### 2.2 Configuration Fields

For Alibaba Cloud Model Studio image and video generation, enter the OpenAI-compatible or native base URL for your Token Plan or pay-as-you-go workspace. Generation uses the native `/api/v1` path on the configured host. Use a key and a generation model supported by your plan.

Each model type supports the following parameters:

| Field (frontend) | Backend field (config.yaml) | Description                  | Remarks                                                                                      |
| ---------------- | --------------------------- | ---------------------------- | -------------------------------------------------------------------------------------------- |
| `api_base`       | `api_base`                  | Base URL for model API        | Use the provider's API endpoint; **do not include `/chat/completions`**; appended automatically |
| `api_key`        | `api_key`                   | Model API key                | Obtained from the model provider; keep confidential                                           |
| `model`          | `model_name`                | Model identifier             | Use exact model ID such as `gpt-4o`, `claude-3-opus`, `deepseek-chat`                                         |
| `model_provider` | `client_provider`           | Model provider type          | Supports `OpenAI`, `DeepSeek`, `DashScope`, `SiliconFlow`, `AscendAffinity`, `OpenRouter` for API format adaptation; video/audio/vision models currently support `OpenAI` only |

> 💡 **Field Mapping**: The frontend panel uses `model` / `model_provider` as display field names; when saved to `config.yaml` they are mapped to backend fields `model_name` / `client_provider`. Both refer to the same thing, only the naming in the config file differs.

> 💡 **Test Function**: The configuration panel provides a **Test button**. After filling in the model configuration, you can click "Test" to verify the API connection. The system will send a simple test request and display "Test Successful" if successful, or show error information otherwise.

![Model Configuration Tab](../assets/images/current-ui-en/07-Configuration-Model-Tab.png)

#### Non-streaming model responses

For a directly selected model in native single-agent chat, set `provider_streaming: false`
under the existing `models.defaults[].model_client_config` entry in `config.yaml`.
This option requires an OpenAI-compatible Chat Completions endpoint that accepts
non-streaming requests. Each model response arrives in full before the agent emits
its text. The agent still sends tool progress and completion events through the
normal chat stream. The default is `true`.

#### Configuration Examples

**OpenAI-compatible API**

```
api_base: https://api.openai.com/v1
api_key: sk-your-openai-api-key
model: gpt-4o
model_provider: OpenAI
```

**DeepSeek**

```
api_base: https://api.deepseek.com/v1
api_key: sk-your-deepseek-api-key
model: deepseek-chat
model_provider: DeepSeek
```

**SiliconFlow**

```
api_base: https://api.siliconflow.cn/v1
api_key: sk-your-siliconflow-api-key
model: Qwen/Qwen2.5-72B-Instruct
model_provider: SiliconFlow
```

**OpenCode Go** (the vendor dialect is identified by `vendor_key`)

```
api_base: https://opencode.ai/zen/go/v1
api_key: sk-your-opencode-go-api-key
model: <model ID, fill in manually>
model_provider: OpenAI
vendor_key: opencode-go
```

> 💡 **OpenCode Go notes**:
> - `model_provider` must be `OpenAI`, and `vendor_key` must be `opencode-go`;
> - `api_base` has no default and must be `https://opencode.ai/zen/go/v1`; fill in a model name your account can actually use;
> - The session-identifying request header (`x-opencode-session`) is derived and injected per session/member automatically, so no manual `custom_headers` is needed;
> - The TUI shows the provider as `OpenCode Go`, but saving still writes `client_provider: OpenAI` + `vendor_key: opencode-go`.

> 💡 **Tip**: Most model providers offer OpenAI-compatible APIs. You can adjust `api_base` and `model` parameters based on your actual provider.

#### Reference-style key declaration (exec:)

To keep plaintext keys out of `config.yaml`, `api_key` may reference a secret-manager read command: the command runs once at process startup and its stdout becomes the key value. Only the command itself appears in the config file:

```
api_key: exec:op read "op://Engineering/OpenAI/apiKey"       # 1Password
api_key: exec:vault kv get -field=key secret/openai          # HashiCorp Vault
api_key: exec:pass show openai/api-key                       # pass
```

**Constraints and semantics**:

- **Command requirements**: a single call, no side effects, stdout is the key. No shell interpretation (pipes `|` and redirects `>` do not work); on Windows, wrap backslash paths in quotes or use forward slashes (e.g., `exec:"C:/tools/op.exe" read ...`).
- **Effect timing and rotation**: resolution happens at process startup and the value stays in process memory. After rotating the key in your secret manager, **restart the service** to pick up the new value.
- **Failure behavior**: a failing command (timeout, non-zero exit, empty output) degrades the field to an empty key with a warning — model calls report auth errors while everything else keeps working. After the failure the reference enters a 5-minute backoff window during which the command is not re-executed; once the window passes, the next config read triggers a fresh resolve. In practice, once the secret manager is fixed, the reference recovers automatically by the next model call — no restart needed. Clicking "Test" on the settings page retries immediately.
- **Settings page interaction**: the edit dialog echoes the reference itself (`exec:...`), never the resolved plaintext; saving without edits preserves the reference. You may also type a new reference command and save — the new command runs immediately on save.
- **Supported scope**: only `models.*.model_client_config.api_key` and `custom_headers` values in `config.yaml` support references; enterprise templates and `${VAR}` env placeholders do not. The dict form of `custom_headers` is supported (the JSON-string form is not).
- **Gateway forwarding constraint (transitional)**: the Gateway process does not yet resolve `exec:` references (copy sync is planned as a separate change). During the transition, some Gateway-forwarded paths cannot use reference-style keys — verify with an actual Worker session call after configuring a reference `api_key`.

#### security-gateway reference keys (sg://)

When enabled, new model `api_key` values are written to the `openjiuwen-security`
encrypted store and `config.yaml` keeps only a reference:

```
api_key: sg://jiuwenswarm/config/models/<model_id>/api_key
```

The reference is resolved when the configuration is loaded, so readers still
receive plaintext. The current scope is
`models.defaults/default/agentos.*.model_client_config.api_key` plus
`models.image_gen.model_client_config.api_key` (and its
`model_config.api_key` alias). `image_gen` has no `model_id` and uses the fixed
binding ID `image_gen`, e.g.
`jiuwenswarm-secrets set-model-api-key --model-id image_gen`; migration
encrypts its plaintext key as well. `models.video/audio/vision` are managed by
the multimodal catalogue (`multimodal`), which persists their credentials in
the catalogue and `.env`; this change does not migrate them. Migration warns
and skips plaintext or `sg://` values in those sections, and
`set-model-api-key` rejects those three IDs; use the multimodal catalogue's
own credential handling for them. Other configuration fields keep their
existing encryption behavior; migration warns (but does not rewrite) plaintext
keys in unsupported sections.

- **Enable**: off by default in regular deployments
  (`JIUWENSWARM_SECURITY_GATEWAY_ENABLED` is not enabled in `.env.template`),
  and on by default under the AgentOS runtime
  (`JIUWENSWARM_RUNTIME_PROFILE=agentos`). Set it explicitly to `1` or `0` to
  override the runtime default, or set `JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR`
  directly.
- **Independent directory**: defaults to `<data-root>/security-gateway/vault`,
  never inside the config directory. Override it with
  `JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR`.
- **Cipher**: `JIUWENSWARM_SECURITY_GATEWAY_CRYPTO_MODE`, `aes` (default) or
  `sm`; it is fixed once the vault is initialized.
- **Set one model key**: run
  `jiuwenswarm-secrets set-model-api-key --model-id <model_id>` and enter the
  key at the prompt (or pass `--key`, though shell history may capture it).
  The command writes the vault record and replaces that model's `api_key`
  in `config.yaml` with the reference.
- **Migrate existing plaintext**: run
  `jiuwenswarm-secrets migrate-model-api-keys`; add `--dry-run` first to count
  without writing. It encrypts plaintext and adds a missing `api_base` binding
  to older `sg://` records; a record whose `api_base_hash` does not match the
  current `api_base` is skipped unless `--rebind-api-base` is passed
  explicitly. `${VAR}`, `exec:` and references pointing at another model are
  skipped.
- **Settings page**: the edit dialog echoes the reference itself (`sg://...`),
  never the resolved plaintext; saving without edits preserves the reference.
- **Model/endpoint binding**: the vault record stores `model_id` (`image_gen`
  uses the fixed ID `image_gen`) and a hash of the normalized `api_base`.
  Loading requires both to match; changing `api_base` or pointing another
  model's reference at this entry degrades to an empty key instead of sending
  the secret to a new endpoint. After a legitimate `api_base` change, run
  `set-model-api-key` again to rebind.
- **Gateway scope**: this phase resolves references in AgentServer and the
  configuration panel; the Gateway configuration copy does not resolve
  `sg://` yet, matching the existing `exec:` transition state.
- **Failure behavior**: an unresolvable reference degrades to an empty key with
  a warning; the `sg://` string is never sent upstream as a credential.

### 2.3 Multi-Model Management and Aliases

The **Model List** section in the configuration panel supports maintaining multiple models simultaneously for quick switching between different models.

Each model entry contains the following fields:

| Field (frontend) | Backend field (config.yaml) | Required | Description |
|------|---------|---------|------|
| `model_name` | `model_name` | Yes | Model name at the API layer (e.g., `gpt-4o`, `deepseek-chat`) |
| `api_base` | `api_base` | Yes | API endpoint for this model |
| `api_key` | `api_key` | Yes | API key for this model |
| `model_provider` | `client_provider` | Yes | Provider (e.g., `OpenAI`, `DeepSeek`) |
| `reasoning_level` | `model_config_obj.reasoning_level` | No | Reasoning level for a preset provider. Available levels depend on the model and protocol. |
| `extensions.reasoning_profile` | `model_client_config.extensions.reasoning_profile` | No | Reasoning template, level, and API value for a custom model using OpenAI or Anthropic. |
| `temperature` | `temperature` | No | Sampling temperature, default `0.95` |

**`alias` Rules**:
- If empty, it automatically defaults to `model_name` when saved;
- Must be globally unique across all configured models: cannot duplicate another model's `alias` or `model_name`;
- When switching models (Web dropdown / CLI `/model <name>`), you can use either `alias` or `model_name` as the identifier.

The model marked with `is_default: true` is the default-used model; you can switch the default flag via the "Set as Default" button.

#### Reasoning templates for custom models

In the personal edition’s web model settings, set **Model provider** to **Custom**. Select **OpenAI** or **Anthropic** under **Protocol** to match the endpoint. **Reasoning** starts at **Use default**, which hides the extra controls. To clear a saved template and let the server control reasoning, select **Use default** again and save.

1. Under **Reasoning**, select **Off**, **Low**, **Medium**, or **High**. A single row appears with **Reasoning template** and **API value**.
2. Choose a template that matches the fields your gateway accepts. Provider names identify request formats. Each model can have its own template, and choosing one leaves the API URL and key intact.
3. Check or edit the API value, then expand **Reasoning parameter preview**. For example, select the OpenAI protocol, the OpenAI template, and **High**. Change `high` to `max`. The preview should show `{"reasoning_effort":"max"}`. Confirm the fields and save.

Editing the model name or API URL in the web app keeps the reasoning level, template, and API value. If you change services, check that the new endpoint supports the selected template.

**Switching protocols keeps the level** and resets the template and API value to the defaults for the new protocol. In the example above, switching to Anthropic keeps **High**, selects the Anthropic template, and resets the API value to `high`. Previewing does not call the model. A successful connection test confirms that the gateway accepted the request. The server determines how it applies the setting.

| Protocol | Reasoning template | Request fields for Low, Medium, and High |
|---|---|---|
| OpenAI | OpenAI | `reasoning_effort` |
| OpenAI | DeepSeek | `thinking.type` set to `enabled` and `reasoning_effort` |
| OpenAI | Z.ai GLM | The DeepSeek fields for this protocol plus `thinking.clear_thinking: false` |
| OpenAI | Alibaba Cloud Model Studio | `enable_thinking: true` and `reasoning_effort` |
| OpenAI | OpenRouter | `reasoning.effort` |
| OpenAI | Together AI | `reasoning.enabled: true` and `reasoning_effort` |
| OpenAI and Anthropic | Alibaba Cloud Model Studio (token budget) | `thinking_budget` as a positive integer below the maximum output tokens. Low, Medium and High default to 1024, 4096 and 8192. |
| Anthropic | Anthropic | `thinking.type` set to `adaptive` and `output_config.effort` |
| Anthropic | DeepSeek | `thinking.type` set to `enabled` and `output_config.effort` |
| Anthropic | Z.ai GLM | `thinking.type` set to `enabled` and `reasoning_effort` |
| Anthropic | Anthropic (token budget) | `thinking.type` set to `enabled` and `thinking.budget_tokens`. The budget must be at least 1024 and less than the maximum output tokens. |

**Off** explicitly requests that the server disable reasoning. The list shows each distinct off format once. Anthropic defaults to `{"thinking":{"type":"disabled"}}`. Select **Alibaba Cloud Model Studio (compatible)** to send `{"enable_thinking":false}`. Under the OpenAI protocol, the OpenAI and OpenRouter templates default to `none` and allow edits. DeepSeek and Z.ai GLM share the DeepSeek option. Alibaba Cloud Model Studio and Together AI each use a fixed switch. vLLM sends `{"chat_template_kwargs":{"enable_thinking":false}}`.

A budget caps the number of reasoning tokens. The model may finish earlier. Choose the format your endpoint supports. Some gateways accept the top-level `thinking_budget` field, while the native Anthropic budget uses `thinking.budget_tokens`.

For model groups, keep the budget below the effective output limit of each route. Route settings take precedence over group settings. Remove legacy controls such as `thinking_strategy` before selecting a custom template. In the TUI, changing the connection or setting a generic reasoning level clears the old template. Renaming the alias preserves it.

**Editing older settings** displays `minimal` as **Low** and `xhigh` or `max` as **High**, preserving the saved API value. Existing `string-thinking` profiles remain editable under **Legacy (thinking)**. New models do not offer this template.

### 2.4 Multimodal Model Usage Examples

Once video, audio, or vision models are configured, JiuwenSwarm enables corresponding multimodal features automatically. Below are application scenarios for each model type:

#### Video Model

Using **GLM-4.6V-Flash11** video understanding API as an example:

When you send a video file to JiuwenSwarm and ask a question, the system will invoke the video model for analysis:

```
User: Analyze this video and list the main scenes.
[Attachment: meeting_recording.mp4]

JiuwenSwarm: Based on video analysis, the main scenes are:
1. Opening remarks (0:00–2:30)
2. Project progress report (2:30–8:15)
3. Issue discussion (8:15–12:00)
4. Summary and next steps (12:00–15:00)
```

![Video Model Configuration Example](../assets/images/config_video_model_demo.png)

#### Audio Model

Using **GLM-ASR-2512** audio model as an example:

When you send an audio file, the system will invoke the audio model for speech recognition or analysis:

```
User: Transcribe this audio recording.
[Attachment: voice_message.m4a]

JiuwenSwarm: Transcription:
"Project review meeting at 3 PM tomorrow in Conference Room B. Please prepare materials in advance..."
```

![Audio Model Configuration Example](../assets/images/config_audio_model_demo.png)

#### Vision Model

Using **GLM-4.6V-Flash11** vision model as an example:

When you send an image and ask a question, the system will invoke the vision model for image understanding:

```
User: Extract data from the table in this image.
[Attachment: data_chart.png]

JiuwenSwarm: Extracted sales data:
- January: 1.2M
- February: 1.35M
- March: 1.48M
Showing an upward trend...
```

![Vision Model](../assets/images/config-vision-model-test.png)

---

## 3. Embedding Configuration

Embedding models convert text into vector representations and form the core of JiuwenSwarm's memory system for semantic retrieval.

### 3.1 Purpose

- **Semantic search**: Vectorize memory content for similarity-based retrieval rather than simple keyword matching
- **Memory recall**: Improve accuracy when querying historical information
- **Hybrid retrieval**: Combine with BM25 full-text search for optimal recall

> 💡 **Tip**: Embedding configuration is optional. If not set, the system uses a mock provider for basic retrieval. Configuring an embedding model improves semantic search precision. See the [Memory](Memory.md) documentation for details.

> 💡 **Frontend Fields and Environment Variables**: The frontend fields below are saved to the `embed` section of `config.yaml`; if not set via the frontend, they can also be injected via environment variables, which take precedence over the config file. Mapping: `embed_api_key` ↔ `EMBED_API_KEY`, `embed_api_base` ↔ `EMBED_API_BASE` (field name in config.yaml is `embed_base_url`), `embed_model` ↔ `EMBED_MODEL`.

### 3.2 Configuration Fields

| Field (frontend) | Backend field (config.yaml) | Description                     | Reference Format                        | Remarks                                   |
| ---------------- | --------------------------- | ------------------------------- | --------------------------------------- | ----------------------------------------- |
| `embed_api_base` | `embed_base_url`            | Base URL for embedding API      | `https://api.siliconflow.cn/v1`         | Embedding service API endpoint            |
| `embed_api_key`  | `embed_api_key`             | Embedding service API key       | `sk-xxxxxxxxxxxxxxxx`                   | Obtained from the service provider        |
| `embed_model`    | `embed_model`               | Embedding model name            | `BAAI/xxx`                              | Chinese-optimized embedding recommended   |

---

## 4. Third-Party Service Configuration

This section summarizes configuration for search and external services. All items below appear on the **Configuration** page (all optional).

| Field | Description | Reference |
| --- | --- | --- |
| `jina_api_key` | Jina; web scraping and some search capabilities | [Jina](https://jina.ai/) |
| `bocha_api_key` | Bocha Web Search | [Bocha Open Platform](https://open.bochaai.com/) |
| `serper_api_key` | Serper Search | [Serper](https://serper.dev/) |
| `perplexity_api_key` | Perplexity | [Perplexity](https://www.perplexity.ai/) |
| `github_token` | GitHub; SkillNet, etc. | [GitHub Tokens](https://github.com/settings/tokens) |
| `teamskills_user_token` | TeamSkillsHub user token | [TeamSkillsHub](https://swarmskills.openjiuwen.com) |

> ⚠️ **Note**: All optional. If unset, related features may be unavailable or fall back to degraded strategies; exact behavior depends on your product version.

Two additional related configuration groups:

- **Free Search Engine Configuration**:
  - Open **Settings > Agent > Web search** to toggle DuckDuckGo and Bing independently. The fields `free_search_ddg_enabled` and `free_search_bing_enabled` persist to `FREE_SEARCH_DDG_ENABLED` and `FREE_SEARCH_BING_ENABLED` in `.env`. Both default to `false`; saved choices survive restart. Changes use the existing search hot-reload path and are read back from the saved configuration.
  - `FREE_SEARCH_PROXY_URL`, `FREE_SEARCH_SSL_VERIFY`, `FREE_SEARCH_DDG_URL`: DuckDuckGo endpoint URL, SSL verification, and proxy URL, written to `.env`. Bing is not enabled by default.
  - Only one of DuckDuckGo or Bing needs to be enabled for native topic search. With both disabled, preset topics and hot lists remain available, but web-search calls fail without contacting a disabled source. SDK tool input `provider=bing` or `duckduckgo` selects only that enabled provider; `auto` permits configured fallbacks within the budget. The removed 360 source cannot be re-enabled with an old `FREE_SEARCH_360_ENABLED` setting; `provider=360` fails explicitly.
  - For Work/default Code conversations, when no paid search API key is configured and both free engines are disabled, the main agent gets browser fallback guidance if `browser_agent` is mounted: if you have not specified a search engine or method, it should use synchronous `task_tool` with `subagent_type="browser_agent"` to discover web sources. This does not force a tool call or change paid/free search selection when configured. Known URLs can still use `fetch_webpage`. Your explicit constraints take precedence; unavailable browser tools must be reported. Search failures, access restrictions, and exhausted budgets do not trigger this configuration fallback. It does not apply to background topic search.
  - Work and default Code agents share an SDK retrieval budget within each invocation: `WEB_RESEARCH_SEARCHES_PER_ENGINE=2`, `WEB_RESEARCH_MAX_ENGINES=2`, `WEB_RESEARCH_MAX_FETCHES=3`, and `WEB_RESEARCH_TIMEOUT_SECONDS=90`. The deadline starts at the first search/fetch. DuckDuckGo and its reader endpoint count as one provider. New invocations get fresh budgets. These limits do not govern custom MCP, browser, or paid-search tools.
  - SDK Bing markets are configured in `.env`, not the settings panel: `FREE_SEARCH_BING_MARKET=en-US` selects the primary profile independently of query language. Supported profiles are `en-US` and `zh-CN`. `FREE_SEARCH_BING_FALLBACK_MARKET` defaults to the other profile; set it to `none` to disable fallback. Identical profiles are tried only once; unsupported values fail explicitly. Only a nonempty result set rejected for low relevance triggers one alternate-market request. Empty results, access restrictions, transport errors, and accepted provisional candidates do not. The primary request consumes one Bing search slot; its single market fallback costs no additional slot, but still uses the remaining retrieval time. The default two slots allow at most two logical Bing searches, each with up to two market requests; rephrasing starts another logical search and requires another slot. These settings apply to SDK Work/Code search, not the legacy MCP Bing implementation.
  - Work/Code SDK search assesses each batch of candidates using the current Agent model, without a separate model setting or API key. Backend-only `FREE_SEARCH_ASSESSMENT_TIMEOUT_SECONDS=15` limits each assessment to 1–60 seconds and the remaining retrieval deadline. Results are labeled relevant, uncertain, or rejected. Missing models, timeouts, and invalid model output report `Assessment status: unavailable`, retain at most two unverified leads, and do not trigger market retries. Direct background search without an Agent model preserves this warning rather than creating a hidden model client.
  - Search rejects structurally invalid targets and candidates assessed as clearly unrelated. Fetch distinguishes `blocked`, `dynamic_shell`, `empty`, and `budget_exhausted` from usable content. HTTP 200 and `Content status: ok` do not prove factual accuracy or freshness. Verify dates and requested fields at the source; report missing fields instead of guessing. No second fetch is mandatory when evidence is sufficient.
  - These behaviors require the matching agent-core changes and a backend restart. Updating Swarm alone does not update an installed SDK. Rebuild the frontend to remove the retired source from an existing settings bundle.
  - If the optional SDK budget Rail cannot be loaded or constructed, Work/Code sessions still start and log a warning; this does not mean retrieval budgets are active. An SDK without the search-result hook returns an explicit search error instead of untracked results. Candidate Core/Gateway forks are for editable development only: wheel, sdist, and frozen builds are blocked until dependency declarations and the lockfile use one consistent official commit per dependency.
- **Other TeamSkillsHub settings**: `teamskills_market_url` (marketplace URL), `teamskills_system_token` (system token), and `teamskills_allowed_download_hosts` (allowed download hosts), configured as needed.

---

## 5. Self-Evolution Configuration

Self-evolution controls Skill experience review and saving, as well as automatic Skill-creation suggestions.

![Turn on automatic evolution and retention of local skills](../assets/images/skill演进_开关.png)

### Configuration

Common self-evolution settings are listed below:

| Setting | Config key | Default | Purpose |
| --- | --- | --- | --- |
| **Automatic evolution and retention of local skills** | `react.evolution.skill_evolution` | `false` | Controls automatic Skill-creation suggestions and Skill evolution together. When off, the related Rails, tools, prompts, watchers, and `/evolve` commands are unavailable |
| **Minimum Reviewer Feedback confidence** | `react.evolution.review_feedback_min_confidence` | `0.7` | Processes only Reviewer Feedback attributions that meet this confidence threshold |

**What happens when enabled:**

- A Single Agent currently runs a self-check every five eligible non-follow-up task iterations by default. A Team Leader runs a self-check whenever a team task is confirmed complete.
- Errors and user corrections are review evidence; they do not necessarily create experience.
- Validated proposals from a Single Agent or Team Leader require user approval or are saved automatically according to `auto_save`.
- The Skill page shows saved experience and its change details.
- `/evolve <skill_name> [user_intent]` starts an immediate evolution review for the named Skill.

> 💡 **Note**: `react.evolution.auto_save` follows the permission profile: Full Access sets it to true, and Default permissions or Smart Approval sets it to false. With `auto_save=false`, Reviewer Feedback-driven Team Skill updates require approval. Explicit use of the general `skill-creator` or `swarmskill-creator` capability is independent from this automatic self-evolution switch.

> ⚠️ **Upgrade note**: An upgrade synchronizes the configuration structure with the new template, but it does not translate values from legacy `enabled`, `auto_scan`, `skill_create`, or related environment variables into `skill_evolution`. If those capabilities were previously enabled, check this switch again after upgrading.

> 📖 For details on the self-evolution mechanism, see [Skill Self-Evolution](SkillSelfEvolution.md).

### TTSE (FACT/TIP dual-track)

TTSE is independent of Skill-body evolution and is controlled by `react.ttse` (agent mode only). See [TTSE](TTSE.md).

| Setting | Path | Default | Description |
|---------|------|---------|-------------|
| **Enable TTSE** | `react.ttse.enabled` | `false` | Mount `TTSERail` (Host skips if agent-core lacks it); also auto-acquires the observability provider for trajectory capture |
| **Induce** | `react.ttse.evolve_enabled` | `true` | Induce FACT/TIP from trajectories |
| **Self-check interval** | `react.ttse.review_interval` | `5` | Ordinary task iterations between self-checks; values below 1 fall back to 5 |
| **Inject** | `react.ttse.inject_enabled` | `true` | Inject system-prompt guidance |
| **Auto-dream** | `react.ttse.dream_enabled` | `true` | Silent bank hygiene |
| **Embedding** | `react.ttse.embedding.*` | `${EMBED_*}` | Optional; hybrid recall when all three resolve |

`store_path`, `inject_mode`, and dream interval / min_hours / ttl are Host-fixed and not user knobs.

---

## 6. Context Compression

Context compression manages dialogue history retention strategies.

![Context Compression Configuration Example](../assets/images/config_context_compress.png)

### Toggle

- **Field**: `react.context_engine_config.enabled`
- **Default**: `true` (enabled)
- **Purpose**: Automatically compress and offload dialogue history when exceeding context window limits to maintain fluent interaction.

When enabled, the system will:

1. Monitor message count and token usage
2. Archive low-priority content when thresholds are reached
3. Preserve lightweight indexes to free space for ongoing tasks

### KV Cache Compute Affinity

KV Cache compute affinity manages Session cache through the unified `agent_hint` protocol.

- **Field**: `kv_cache_affinity_config.enable_kv_cache_affinity`
- **Default**: `false` (disabled)
- **Purpose**: When enabled, the system prefetches, offloads, and evicts KV Cache along the Session lifecycle.


**Enable from the UI**: In Models, select a custom OpenAI-compatible service and turn on “This service supports Ascend KV-Cache affinity”. Save it, then enable “Experimental → Enable KV-Cache affinity”. The model declaration is stored as `model_client_config.extensions.kv_cache.mode: affinity`.

At least one configured inference model must support affinity; the default model may still use a cloud API. Without a supporting model, the switch stays off and a top toast explains why. Removing or revoking the last supporting model turns the global switch off. Disabling the switch preserves model declarations. Actual calls use affinity only for capable models, while cloud models follow their normal request path. Admission reads local declarations without probing the service.

**KV Cache Explanation**:
- KV Cache is a cache used by large language models during inference to store intermediate computation results
- As conversation rounds increase, KV Cache continues to grow, consuming significant GPU memory
- Suspended Sessions can offload cache, resumed Sessions can prefetch it, and permanently released Sessions evict it.

**Applicable Scenarios**:
- Long-running conversations requiring extensive history retention
- Environments with limited GPU memory
- Tasks requiring ultra-long context processing

> 📖 For details on the context compression mechanism, see [Context Compression & Offloading](ContextCompression.md).

---

## 7. Tool Security Guardrails

Security guardrails enforce permission checks during tool invocation.

![Tool Security Guardrails Configuration Example](../assets/images/config_tool_security_guard.png)

### Toggle

- **Field**: `permissions.enabled`
- **Default**: `false` (disabled)
- **Purpose**: When enabled, the system performs permission checks before sensitive tool operations and follows policies to allow, prompt for confirmation, or deny actions.

When enabled, the system will:

1. Check permission rules for each tool call
2. Resolve action: `allow`, `ask`, or `deny`
3. Prompt user confirmation for `ask`-classified operations

### Example Permission Rules

```yaml
permissions:
  enabled: true
  schema: tiered_policy
  permission_mode: normal  # normal | strict; maps severity to action
  defaults:
    "*": "allow"           # Allow all actions by default
  tools:
    bash: ask              # Require confirmation for command execution
    powershell: ask
    mcp_exec_command: ask
    write_file: ask
  rules:
    - id: shell_allow_ls
      tools: [bash, powershell, mcp_exec_command, create_terminal]
      pattern: "ls *"
      severity: LOW        # normal mode: LOW/MEDIUM → allow
    - id: shell_ask_rm
      tools: [bash, powershell, mcp_exec_command, create_terminal]
      pattern: "rm *"
      severity: HIGH       # normal mode: HIGH/CRITICAL → ask
```

---

## 8. Memory Sensitive-Info Filtering

Memory sensitive-info filtering protects user privacy by preventing sensitive information from being written to the memory system.

### Toggle

- **Field**: `memory.forbidden_memory_definition.enabled`
- **Default**: `false` (disabled)
- **Purpose**: When enabled, the system automatically detects and filters sensitive information before writing to memory, matching against `memory.forbidden_memory_definition.patterns`.

> 💡 **Note**: This switch is off by default and must be enabled manually. When enabled, the system matches sensitive information according to `forbidden_memory_definition.patterns`; the `description` field records the filter policy description text (Chinese/English).

### Filtered Content Types

The system automatically identifies and filters the following types of sensitive information:

| Type | Description | Example |
| --- | --- | --- |
| **Personal Identity Information** | Names, ID numbers, phone numbers, etc. | Zhang San, 110101199001011234 |
| **Bank Account Information** | Bank card numbers, Alipay/WeChat accounts | 622202\*\*\*\*\*1234 |
| **Address Information** | Detailed home or company addresses | No. X Street, Chaoyang District, Beijing |
| **Email Addresses** | Personal or work email | xxx@example.com |
| **Passwords / Keys** | Various passwords, API keys, etc. | password123, sk-xxxx |

> 📖 For details on the memory system, see the [Memory](Memory.md) documentation.

---

## 9. Symphony configuration

The user configuration is `~/.jiuwenswarm/config/config.yaml`. The `symphony` node is validated directly as Core `SymphonyConfig`. Swarm resolves host directories, environment variables, product defaults and session model context. Explicit values win; unknown fields report their complete path.

### Switches, models and sessions

- `retrieval.enabled` controls tree retrieval. Both `orchestration.enabled` and `orchestration.experience.enabled` must be on to record new graph observations and distill skill packs. Swarm defaults these switches to `false`, and `null` inherits the default.
- The Orchestration Experience switch saves `orchestration.experience.enabled`. Set `orchestration.plan.dynamic_graph_enabled` independently to use existing dynamic observations in planning.
- Tree and graph builds use the host default model. Online planning uses the current session model. There is no retrieval-specific `llm` configuration. Fingerprint `max_output_tokens: null` inherits the host model output budget.
- Discovery derives `retrieval.prompt.context_window_tokens` from the actual session model unless explicitly configured. Saved settings affect new sessions; existing sessions retain their frozen budget and index version. Tools and prompt Rails share one Discovery session.
- `capability.sources` lists Skill and standalone expert directories by `type` and `root`. They share a taxonomy. Graph and Flow require exactly one Skill source. Plugin and selected MCP capabilities belong only to their session views. Session visibility and disabled filters still apply.

### Directories and rebuilding

If `capability.sources` is omitted, Swarm uses the workspace `skills` directory and any existing `plugins/agent_templates/local` and `plugins/agent_templates/built_in` directories. An explicit list replaces these defaults. An empty `storage.artifact_root` resolves to workspace `symphony/runtime`, overridable through `SYMPHONY_ARTIFACT_ROOT`. Collections with multiple directories or expert sources build their taxonomy under `taxonomy_collections/<scope_id>` inside that root. Existing single-Skill artifacts retain their paths.

Old top-level `paths`, `fingerprint`, `build`, `skill_retrieval`, `evolution` and model-backend nodes are rejected. Old signatures and layouts are not reused. Rebuild with the new configuration; old directories are neither migrated nor deleted automatically. Failed refreshes preserve the last published version; cancellation prevents publication.

For the flattened retrieval configuration, fetch the updated YAML template. Current Runtime indexes and v2 Discovery session snapshots can be reused.

### Build and discovery settings

Paths below are relative to `symphony`. Main-template values are explicit settings, distinct from omitted-field defaults.

| Setting | Default / template | Purpose |
|---|---|---|
| `capability.scan.max_depth` | `1` | Capability directory scan depth. Set `null` to leave depth limited only by the scan budget. |
| `capability.fingerprint.extraction.max_concurrency` / `batch_size` | omitted `1/1`, template `4/2` | Extraction; effective concurrency is capped by graph build concurrency |
| `orchestration.build.max_concurrency` / `matching.batch_size` | omitted `1/12`, template `4/16` | Relation matching concurrency and batch size |
| `orchestration.min_edge_confidence` | `0.5` | Shared graph build and planning threshold |
| `orchestration.build.matching.require_consensus` | `false` | Require relation consensus |
| `orchestration.plan.mode` | `fast` | Supports `fast` and `beam`; `top_k` only affects beam search |
| `retrieval.index_build.structure.branching_factor` / `max_depth` | `128/6` | Split-threshold base and depth; Yuanrong explicitly uses branching `12` |
| `retrieval.index_build.structure.max_capabilities_per_node_multiplier` | `1.5` | Recursive leaf capacity multiplier; not a one-shot splitting rule |
| `retrieval.index_build.structure.root_categories` | `null` | Root category list or file; optional `children` preset lower levels |
| `retrieval.index_build.request.max_concurrency` / `timeout_seconds` | `2/420` | Tree request concurrency and timeout in seconds |
| `retrieval.index_build.request.classification_batch_limit` | `32` | Recursive classification batch size |
| `retrieval.index_build.task.total_timeout_seconds` | `0` | Total build timeout; zero means unlimited |
| `retrieval.output.max_chars` | `12000` | Directory operation output character limit |
| `orchestration.experience.acceptance.min_successes` | `3` | Successful evidence count required for Flow acceptance |

Root categories stabilize the directory skeleton: provide `id`, `name`, `description` and optional `select_when`, `dont_select_when`, `children`. This example explicitly enables the features; the product template keeps them off. Rebuild after changing build policy. Planning, Flow acceptance and display settings do not invalidate the tree cache unnecessarily.

```yaml
symphony:
  capability:
    sources:
      - type: skill
        root: /path/to/skills
    fingerprint:
      extraction:
        max_concurrency: 4
        batch_size: 2
        max_output_tokens: null
  storage:
    artifact_root: ""
  retrieval:
    enabled: true
    index_build:
      structure:
        branching_factor: 128
        max_depth: 6
        max_capabilities_per_node_multiplier: 1.5
        root_categories:
          - id: office-docs
            name: Office documents
            description: Read, edit and generate office files.
      request:
        max_concurrency: 2
        max_retries: 2
        timeout_seconds: 420.0
        classification_batch_limit: 32
      task:
        total_timeout_seconds: 0.0
        preserve_previous_index_on_failure: true
    use_existing_index: true
    output:
      max_chars: 12000
  orchestration:
    enabled: true
    min_edge_confidence: 0.5
    build:
      max_concurrency: 4
      matching:
        batch_size: 16
        require_consensus: false
    plan:
      mode: fast
      max_depth: 4
      dynamic_graph_enabled: true
    experience:
      enabled: true
      acceptance:
        min_successes: 3
        min_pack_success_rate: 0.8
```

---

## 10. Advanced Configuration

Beyond the **Configuration** page, the product may use a **main configuration** for timeouts, temperature, context thresholds, and toggles that work together with **context compression**, **permissions**, **memory restrictions**, and similar UI switches. The main config file is typically located at:

```text
~/.jiuwenswarm/config/config.yaml
```

### 10.1 Common logical keys (conceptual paths)

These are **conceptual** paths in the main configuration for cross-reference with ops or release notes; they are **not** a one-to-one list of every UI field.

| Item (conceptual path) | Description | Typical default |
| --- | --- | --- |
| `preferred_language` | UI language | `zh` |
| `models.*.model_client_config.timeout` | Model request timeout (seconds) | `1800` |
| `models.*.model_client_config.verify_ssl` | Verify SSL | `false` |
| `models.*.model_config_obj.temperature` | Temperature | `0.95` |
| `react.context_engine_config.dialogue_compressor_config.trigger_context_ratio` | Dialogue compression trigger ratio of the effective context budget | `0.8` |
| `react.context_engine_config.dialogue_compressor_config.min_target_context_ratio` | Dialogue compression target lower bound (fraction of window) | `0.1` |
| `react.context_engine_config.round_level_compressor_config.trigger_context_ratio` | Round-level compression trigger ratio of the effective context budget | `0.8` |
| `react.context_engine_config.round_level_compressor_config.min_target_context_ratio` | Round-level compression target lower bound (fraction of window) | `0.1` |
| `react.context_engine_config.round_level_compressor_config.keep_recent_messages` | Round-level compression: number of recent messages to keep | `4` |

<a id="dotenv-configuration"></a>

### 10.2 Runtime parameters outside the Configuration page

Fine-grained options for browser automation, network proxies, or some search paths may be supplied by the **runtime or deployment template** and **may not** appear on the **Configuration** page. Typical users only need required UI fields and business keys; leave the rest to admins or ops.

### 10.3 Precedence (conceptual)

Generally, from highest to lowest: **values you save in the web Configuration UI** → **environment-injected variables** → **built-in product defaults**. Exact behavior depends on your version and deployment.

> 💡 **Tip**: If changes do not seem to apply immediately, wait briefly or ask an admin whether services have reloaded.

---

### Enterprise link mTLS

In an enterprise `full` deployment, `JIUWENSWARM_LINK_MTLS_MODE=enforce` uses mutual TLS for internal HTTP/SSE traffic. The user and management planes share Gateway port `19000`. When `enforce` is set, AgentServer requires an explicit edition. For the enterprise edition, AgentServer requires its TLS identity, and the user Web backend rejects WebSocket upgrades. Enterprise `off` and the personal edition follow their existing transport settings.

### Enterprise built-in skill auto-install

When the enterprise AgentServer starts, it copies the whitelisted built-in skills into the tenant workspace by default. The copy runs while a new tenant workspace is first initialized and adds seconds to that user's first request. To skip it, set `JIUWENSWARM_SKIP_BUILTIN_SKILLS_AUTO_INSTALL=1` in the AgentServer process environment.

- `true`, `yes`, `on` and `enabled` behave the same as `1`.
- Unset, empty, or any other value (such as `0` or `false`) keeps the existing behavior: the skills are copied.
- Only the startup copy is affected. Built-in skills already in a workspace stay as they are.
- Restart AgentServer after changing the variable. The personal edition is not affected.

## 11. Skill Sync Configuration (Split Server / Client Deployment)

When the Server and the Client are deployed separately, each side keeps its own skill library (`~/.jiuwenswarm/agent/workspace/skills/`). The skill sync API (`/skill-sync/*`: diff / package / apply) lets a client synchronize its local skills with the server. The capability is **off by default** and must be enabled explicitly.

### 11.1 Configuration keys

These keys live in the main config file (`config.yaml`) and must be edited manually:

| Key | Description | Default |
| --- | --- | --- |
| `skill_sync.enabled` | Whether the skill sync API is enabled | `false` |
| `skill_sync.token` | Bearer token for the sync API; **must be non-empty to enable**; verified uniformly across all three endpoints (diff / package / apply) | empty (disabled) |

```yaml
skill_sync:
  enabled: true
  token: "<your strong random token>"
```

### 11.2 Environment variable

| Variable | Description |
| --- | --- |
| `JIUWENSKILL_SYNC_TOKEN` | Overrides `skill_sync.token`; intended for container / split-deployment injection. Once set, a token is considered configured without touching the config file |

> ⚠️ **Security notes**:
> - With no token configured (both config and environment empty), the endpoints always return 503 — **there is no "empty token passes" path**;
> - The token guards all three endpoints (diff / package / apply); a wrong token returns 401;
> - Production traffic must use HTTPS (or equivalent transport-layer encryption / mTLS);
> - Quotas: apply uploads are limited to 60MB per request (413 beyond); package batches are limited to 100 skills / 5000 files / 100MB uncompressed / 50MB zip (the upload limit sits above the package limit to leave headroom for multipart overhead).

For the protocol details (SkillDigest format, diff state machine, error codes, the `checksum_algo_version` algorithm-version alignment requirement, and the pull-only rule for builtin skills), see the "Split Server / Client Deployment: Skill Sync API" section of the [Skills doc](Skills.md).

---

## Publishing keys and MCP credentials

The first use of marketplace publishing or access to an MCP credential migrates its legacy file. After migration, `marketplace/publishing/scope.key` and `mcp/credentials/<name>.json` contain only references. Keep the original machine and user account available until legacy encrypted credentials have been migrated.

Linux and macOS use Security Gateway Vault. Windows uses current-user DPAPI. The default storage directory is `security-gateway/vault` under the data root. Set `JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR` to override it. Use the same directory and account across processes. References are bound to workspace file paths. Protect the store when backing up the workspace and restore it at the original paths. If storage is unavailable, the original files remain in place and new secrets cannot be saved in plaintext.

## FAQ

### Q: Configurations not taking effect after saving?

A: The system hot-reloads configuration after saving (and only schedules a process restart when necessary). Please wait a few moments and retry. If issues persist, verify configuration format correctness.

### Q: How to view the currently active model?

A: Model information is displayed on the configuration panel. You may also check system logs for the actual model being called.

### Q: Are multimodal models required?

A: No. Video, audio, and vision models are optional and only required for their respective multimodal functions.

### Q: Does `api_base` need the `/chat/completions` suffix?

A: No. `api_base` only needs to go up to the version level (e.g., `https://api.openai.com/v1`); the system appends `/chat/completions` automatically. Adding the suffix manually may cause duplicate request paths and errors. Use the "Test" button to verify connectivity after configuration.

### Q: What to do when `alias` conflicts in the model list?

A: `alias` must be globally unique across all configured models and cannot duplicate another model's `alias` or `model_name`. When left empty, the system auto-assigns it as `model_name`. On conflict, manually assign a different `alias`; when switching models (Web dropdown or `/model <name>`), either `alias` or `model_name` can be used as the identifier.

### Q: What happens if Embed configuration is not filled in?

A: No critical impact. Embed is optional; when unset, the system uses a Mock Provider for basic retrieval. Configuring it provides more precise semantic search and better memory recall. Chinese-optimized embedding models are recommended.

### Q: Is Tool Security Guardrails enabled by default?

A: No. Tool Security Guardrails corresponds to `permissions.enabled`, which defaults to `false` (disabled). When enabled, the system checks permission rules before sensitive tool operations (such as `bash`, `write_file`) and resolves to `allow`/`ask`/`deny`, prompting a confirmation dialog for `ask`.

### Q: How to apply changes after directly editing `~/.jiuwenswarm/config/config.yaml`?

A: The system automatically detects and hot-reloads the file after saving (most settings take effect immediately; a few require a process restart). If changes do not apply after a long time, check the YAML format or re-save via the Web configuration panel to trigger a refresh.

---

## Observability and trajectory configuration

The template enables `observability.enabled` by default. An explicitly configured
`observability` mapping also defaults to enabled when the field is omitted. An
absent, null or non-mapping section is disabled at runtime, so a minimal config
does not start an exporter by itself. UI and evolution capture still work without
this section; explicit debug force retains its separate export intent.

`observability.enabled` controls export for Agent, Team and Code in the same
AgentServer process. After editing `config.yaml`, the next request through any
of these modes refreshes all Swarm export demands, including an idle mode's
demand. Turning it off preserves capture needed by evolution or plugins.
Explicit debug force and externally initialized providers retain their own
export intent.

The SQLite trajectory data plane records unconditionally: neither
`trajectory_ui` switch controls recording. `diagnosis_enabled` toggles the
Diagnosis and Attribution entry, the diagnosis service and the trajectory
read API (queries answer 503 `TRAJECTORY_DISABLED` while it is off); `enabled`
is a legacy key kept for compatibility. The writer follows process/owner
lifecycle and stops only on shutdown; recorded files are unaffected by the
switches. Saving the file alone does not synchronously change an idle
process's provider or writer state. Code shares the Agent lifecycle; it does
not introduce a separate observability switch.

## Starting local JiuwenBox from configuration

Initialization copies the resource template to `config/config.yaml` in the data directory, which defaults to `~/.jiuwenswarm/config/config.yaml`. The template disables sandbox execution by default. Set `sandbox.enabled` to `true` in the new instance's config and restart Swarm.

```yaml
sandbox:
  enabled: true
  type: jiuwenbox
  startup_mode: internal
  url: http://127.0.0.1:8321
  use_random_token: true
```

Swarm runs the JiuwenBox installed by `openjiuwen-security`. If `policy_file` is omitted, Windows uses the packaged `windows-policy.yaml` and Linux uses `code-agent-policy.yaml`. You can provide a packaged template name or an absolute path to a custom policy.

In a managed Windows sandbox, `grep` uses ripgrep when it can run inside the sandbox. It checks paths configured through `OPENJIUWEN_RG` and `ICODE_RG`, as well as installed copies available to the sandbox. If none can run, it falls back to PowerShell `Select-String`. The `type` and `multiline` options require ripgrep.

On Windows, Swarm shares its managed workspace by default. To share another directory, select it as the session project or set `JIUSWARM_SANDBOX_PROJECT_DIR`.

The Windows service requires a Bearer token. The example generates one for the current Swarm process. To use a fixed token, set `use_random_token` to `false` and provide `sandbox.token`.

Before starting a managed Windows sandbox, Swarm runs JiuwenBox's `win_setup ensure` with the effective policy. The same process applies when the configuration already enables the sandbox and when a user runs `/sandbox enable`. An unprivileged process requests administrator approval only if the account, network rules, or directory permissions need preparation. Swarm waits up to 180 seconds, including time for administrator approval. Cancellation, timeout, and setup failure prevent that startup and are reported in the startup log or the `/sandbox enable` response.

For a normal stop on Windows, Swarm attempts to send `CTRL_BREAK_EVENT` so JiuwenBox can clean up its instances and permissions. If shutdown reaches the `atexit` fallback, Swarm calls `terminate()` on the child process, skipping JiuwenBox's normal cleanup. JiuwenBox attempts to reclaim stale ACLs on its next startup.

To diagnose setup separately, run the official command from the Swarm repository with its synced environment.

```powershell
.\.venv\Scripts\python.exe -X utf8 -m jiuwenbox.supervisor.win_setup ensure --policy-path .\.venv\Lib\site-packages\jiuwenbox\configs\windows-policy.yaml
```

If using a custom policy, pass that same policy to the setup command. To disable local sandbox startup and execution, set `sandbox.enabled` to `false` and restart. Template sync preserves the sandbox mode, address, and explicit authentication settings of existing instances.

## Keeping sessions and SQLite trajectories indefinitely

Merge these fields into the existing sections in `config/config.yaml` under the data directory:

```yaml
session_cleanup:
  retention_days: 0
trajectory_ui:
  retention_days: 0
  discard_final_span_frames: false
```

`session_cleanup.retention_days` defaults to `30`. Sessions expire by directory modification time, and orphan file-operation logs are cleaned separately. Zero disables both automatic cleanup operations. The legacy `CLEANUP_PERIOD_DAYS` environment variable overrides the configuration; zero also disables cleanup there. Invalid or negative settings fall back to the default.

`trajectory_ui.retention_days` defaults to `7`. Zero disables both expiry of records inside SQLite and sweeping of idle session databases, including WAL/SHM files. `discard_final_span_frames` defaults to `true`, deleting stream frames replaced by a completed span's final record; set it to `false` to keep these frames too.

Restart services after editing. Session archival requires an explicit operation; there is no scheduled automatic archival. These settings leave manual archive/delete operations and ordinary log/OTel file-exporter rotation available. Disk usage grows as history accumulates.

When the SQLite schema is incompatible, the SQLite backup API first saves the old database, including committed WAL contents, as a standalone database. Only a successful backup permits rebuilding the active store. Archives keep the original filename and schema inside a sibling directory named `<database-filename>.schema-<old-version>.<UTC-timestamp>.<unique-id>.archive/`. They are never automatically expired or overwritten by later upgrades. Archive failure stops initialization and preserves the original database. Read archived history offline with tools compatible with its old schema; the current trajectory UI reads only the new database.


## Remote ADX tools

AgentOS uses `sandbox.type: adx-environment`. Deployment prepares the runtime, rootfs template, mounts and network policy; AgentServer binds the current node endpoint and credentials. Tool user/group names are resolved to numeric IDs in AgentServer before ADX dispatch. Existing files and workspace ownership are preserved.

### Dataset evaluation

Set `JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY=1` before starting the agent server to enter evaluation mode. The switch controls both history writes and capability assembly:

Server evaluation clients select the standalone mode with `mode="normal"` when creating a session and sending requests. All channels (including Web) accept the mode; the Web UI offers no mode entry yet, so callers must pass the parameter explicitly. The server resolves the legacy `minimal` value to `normal`. The evaluation switch applies independently to Work, Code, and Normal.

- Each single-agent Normal, Work or Code evaluation uses a fresh session ID. Send `session.create` and `chat.send` to the same Worker. Evaluation clients with a unique session ID can also send `chat.send` directly with explicit mode and project parameters.
- A turn can include multiple model and tool calls. Collect the answer and usage from live responses. The Worker keeps metadata and prompt state in memory until the turn ends. It saves no transcript, checkpoint, context snapshot or usage ledger for recovery. Tool changes to the workspace persist. Evaluation reduces routine logging while retaining warnings and errors.
- In evaluation mode, new single-agent sessions retain base prompts, file and shell tools, streaming, and context compression. Work and Code use the built-in filesystem tools and `todo_write`, with their existing image-read settings. Code also loads its existing project instruction files (`agent.md` and `claude.md`). Normal exposes `bash` and `read_file`, including its existing image-read capability.
- Work and Code honor `progressive_tool_enabled` and `progressive_tool_optimize`. When progressive disclosure is enabled, `tool_search` and `tool_call` operate on registered deferred tools within the evaluation allowlist. Normal exposes its tools directly.
- The first request skips optional plugins, MCP, user Rails, subagents, long-term memory, review, and approval. Set up the evaluation workspace and its execution boundary before starting the agent.
- Evaluation disables next-input suggestions. Single-agent Work and Code text requests skip interactive A2UI instructions. Explicit A2UI client events still follow the configured A2UI settings.

The option is disabled by default. Evaluation results apply to the reduced set of prompts and tools.

## Deployment policy for Web path pickers

`JIUWENSWARM_NATIVE_PICKER_ALLOWED` is a trusted internal capability (`1`/`0`) resolved by the launcher before the first user dotenv load (including `--dotenv`). It only states whether the server may run native dialogs for Web `path.select_directory` / `path.select_files` interactive requests; it does not infer request kinds or require a mode enum. When it is `1` and the local interactive session is valid, `interactive=true` directory/attachment requests may open native dialogs on the AgentServer (Worker) host, never in the Gateway process. Enterprise, AgentOS, SSH sessions, or headless Linux without `DISPLAY`/`WAYLAND_DISPLAY` always deny native dialogs and cannot be widened by requests or `.env`. `JIUWENSWARM_HEADLESS=1` used by `jiuwenswarm-start debug` only hides console windows and is not treated as absence of a GUI session. `interactive=false`/omitted requests keep the legacy workspace semantics (workspace resolution, single-level enumeration and image budget protection) regardless of this capability; `interactive=true` when denied returns `UNSUPPORTED` and never falls back to enumeration. `path.select_file` stays local in the Gateway and does not reach AgentServer.

Trusted launchers (`start_services` / `jiuwenswarm.app`) resolve and write the internal key before dotenv loads; `jiuwenswarm-agentserver` and Workers inherit the same capability value. The key is in `DEPLOY_PRESERVED_ENV_KEYS`, so later `load_dotenv(override=True)` cannot override it. Standalone unknown/remote launches default to denied (`0`). Local deployments do not need to set it; to force-disable native dialogs, set `JIUWENSWARM_NATIVE_PICKER_ALLOWED=0` in the trusted launcher environment (not a user `.env`). Workers declare the frozen boolean `native_picker_allowed` in their first HELLO, and after validating process identity and deployment the Supervisor requires exact boolean agreement; a missing or wrongly typed value is unconfirmable. A reused resident Worker with a mismatched capability is retired and rebuilt through the controlled flow at most once; a remaining mismatch refuses readiness, and `0` or strings are never treated as allowed.

Request validation and responses: AgentServer validates `interactive` before any IO; omission means a legacy workspace request and an explicit value must be boolean (null, numbers, and strings return `BAD_REQUEST`). `initial_dir` may be missing or null and strings are stripped; `allow_multiple` defaults to true and a non-boolean explicit value returns `BAD_REQUEST`. Retired experimental control fields `picker_version`/`selection_mode`/`picker_result` are explicitly rejected (`BAD_REQUEST`) rather than silently treated as enumeration. When `interactive=true` and policy allows, the native implementation is imported lazily: directories reuse the `agent-gateway` directory picker and generic dialog tools and return `{path, cancelled}`; attachments are orchestrated by `jiuwenswarm`'s own attachment module (filtering, platform parameters, normalization, cancellation and budget live in this repository; only low-level dialogs and shared constants reuse `agent-gateway`) and return the user's actual selected entries as `{files, cancelled}` (never using `files[0]` as a single choice), with cancellation returning `cancelled: true`. Missing backend or busy window returns `UNSUPPORTED`; internal deadline expiry returns `AGENT_SERVER_TIMEOUT`; unexpected multiple selections for a single choice or oversized metadata returns `INTERNAL_ERROR`. Before replying, paths and filenames undergo strict UTF-8 representability checks: invalid entries are skipped per item while valid ones stay, invalid entries consume no budget and are not recorded in history, and when all user-selected files are unrepresentable the result is `BAD_REQUEST` rather than cancellation. Workspace enumeration skips symlinks/reparse points, special file types and unrepresentable filenames, and reads metadata and contents from the same validated file object; platforms without equivalent replacement protection keep only safe metadata without inline contents. Responses carry no internal marker field, and logs never include absolute paths, image contents, or native stderr. The picker mutex only covers one Worker process and does not promise cross-process exclusion.

Timeout and inline image budget: native dialogs use a 560s total budget across all candidate backends without resetting on fallback (timeout and cancellation never try the next backend); Windows Tk dialogs run through a `-m` subprocess module entry under this deadline, and timeout terminates the child and releases the picker mutex so later selections can proceed. The Gateway picker proxy timeout is 590s (only when `interactive=true`) and the Web frontend wait timeout is 600s (the inner deadline fires first). Native attachments share the aggregate inline budget derived from the actual send budget minus envelope headroom (currently 6 MiB - 512 KiB), estimated before reading image bytes: images over the 10 MiB per-file cap or exceeding remaining inline budget keep metadata with `error="image_too_large"` (never silently dropped and bytes of over-budget images are not read; this is a visible compatibility change), and metadata alone exceeding the budget returns `INTERNAL_ERROR`. Legacy/workspace enumeration over budget omits `base64` while keeping metadata as before.

**Deployment admission**: interactive requests require AgentServer support for `interactive` and an `agent-gateway` version whose native tools are bounded (cumulative timeout, image budget, standalone `tk_dialog` entry); the Gateway keeps the directory picker and generic dialog tools, while the attachment module and file descriptions are executed by the AgentServer's own implementation. In rolling upgrades, finish upgrading target AgentServers and their Gateway dependency before routing new Gateway traffic that sends `interactive` (or upgrade both together in one delivery artifact). Never point a new Gateway at an old AgentServer pool: the old side ignores `interactive` and returns legacy workspace enumeration with no distinguishable response marker.
