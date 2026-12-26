# Rails in `rails/<name>_rail.py`

Subclass `openjiuwen.harness.rails.base.DeepAgentRail` to observe or modify execution through lifecycle hooks. See section 2 of `fill-package.md` for when to use a rail.

## Skeleton

```python
from typing import Any

from openjiuwen.harness.rails.base import DeepAgentRail


class MyRail(DeepAgentRail):
    """Describe when this rail runs and what it changes."""

    def __init__(self) -> None:
        super().__init__()
        self._agent: Any | None = None

    def init(self, agent: Any) -> None:
        self._agent = agent

    def uninit(self, agent: Any) -> None:
        self._agent = None
```

This skeleton needs at least one working hook. The runtime passes the agent to `init`. Use `self._agent` to access its prompt builder and `ctx.inputs` for event data.

## Lifecycle hooks

Callbacks receive an `AgentCallbackContext`. Decide which hook you need, what to read, what should change and how to store or clean up state. Implement only the required hooks. Do not use nonexistent attributes such as `ctx.messages`, `ctx.prompt` or `ctx.prompt_assembler`.

| Hook | `ctx.inputs` type | Purpose |
| --- | --- | --- |
| `before_invoke` | `InvokeInputs` | Read the query and initialize turn state. |
| `after_invoke` | `InvokeInputs` | Read the result, summarize, audit or persist it. |
| `before_model_call` | `ModelCallInputs` | Read messages and inject prompt content. |
| `after_model_call` | `ModelCallInputs` | Audit or modify the response. |
| `before_tool_call` | `ToolCallInputs` | Validate or update the tool name and arguments. |
| `after_tool_call` | `ToolCallInputs` | Audit or filter the result and update state. |
| `before_task_iteration` | `TaskIterationInputs` | Check or adjust the query before an iteration. |
| `after_task_iteration` | `TaskIterationInputs` | Count iterations, steer the task or end it. |

## Dynamic prompts

Cache `agent.system_prompt_builder` in `init`. In `before_model_call`, pass a `PromptSection` with both `cn` and `en` content. Do not pass a plain dictionary to `add_section` or a single string as the content. Reuse a stable name to replace the prior section without duplicating it. Remove it when its condition no longer holds and in `uninit`.

```python
from openjiuwen.core.single_agent.prompts.builder import PromptSection

builder.add_section(PromptSection(
    name="my_section",
    content={"cn": "...", "en": "..."},
))
# Cleanup: builder.remove_section("my_section")
```

## Model responses and turn summaries

In `after_model_call`, inspect `ctx.inputs.response` or make deterministic changes to `response.content`, which can be a string or a list. Tokens may already have been streamed. Neither this hook nor `after_invoke` can retract output already delivered to the user.

## Tool calls

Read or change `tool_name` and `tool_args` before a call and `tool_result` afterward. Parse JSON strings such as `ToolCall.arguments` before checking whether arguments form a dictionary.

```python
raw = ctx.inputs.tool_args
args = json.loads(raw) if isinstance(raw, str) else (raw or {})
if not isinstance(args, dict):
    args = {}
# From here on, use only args.get(...)
```

When rejecting a call, set `ctx.extra["_skip_tool"] = True` and fill in both `tool_result` and `tool_msg`. For a skipped or rewritten result, set `tool_result` explicitly. Use a `ToolMessage` with the current `tool_call_id` for `tool_msg`, never a string or dictionary.

## Periodic checks and termination

In `after_task_iteration`, read `iteration` and `result`. Track counts, update state and steer with `ctx.push_steering(...)`. To end the task, call `ctx.request_force_finish({"output": "...", "result_type": "answer"})`.

## Working with a custom tool

When an expert has both components, let the rail observe, aggregate, audit and trigger behavior. Let the tool query state or perform explicit actions.

- Share one state file per session. The rail gets the ID from `ctx.session.get_session_id()` and the tool from `kwargs["session"].get_session_id()`.
- Use `get_workspace()` as the state root. Fail clearly if unavailable. Write atomically with a temporary file and `os.replace`. Follow the state rules in `tool-spec.md`.
- Use package-relative imports such as `from ..tools.xxx import ...`. Never use `from tools.xxx import ...`, `import tools` or change `sys.path`.
- Never have the tool scan `agent.rails` or accept a rail, agent, session or workspace through its constructor.

## Implementation requirements

- Use a no-argument constructor, snake_case filenames and a PascalCase class name matching `rails[].class` in the manifest.
- Remove placeholder hooks that only use `pass` or `return`. Ensure `get_callbacks()` is nonempty.
- Never write files or create directories in `__init__` or `init`. Clear prompt sections and runtime references in `uninit`.
- Use module globals only for disposable caches, never as authoritative cross-session state.
- Log recoverable errors and degrade gracefully. Never swallow a policy decision such as a security denial.
- Follow `@references/code-quality.md`.
