# Tools in `tools/<name>_tool.py`

Subclass `openjiuwen.core.foundation.tool.Tool` and describe the action in a `ToolCard`. Use a snake_case filename and a PascalCase class name that exactly matches `tools[].class` in the manifest.

## Skeleton

```python
from openjiuwen.core.foundation.tool import Tool, ToolCard

class MyTool(Tool):
    def __init__(self) -> None:
        super().__init__(
            ToolCard(
                id="my_tool",
                name="my_tool",
                description="Describe what the tool does and when to call it.",
                input_params={
                    "type": "object",
                    "properties": {
                        "param1": {"type": "string", "description": "Describe the first parameter."},
                    },
                    "required": ["param1"],
                },
            )
        )

    async def invoke(self, inputs, **kwargs):
        return {"success": True, "result": "..."}

    async def stream(self, inputs, **kwargs):
        yield await self.invoke(inputs, **kwargs)
```

## Construction and invocation

- Support construction with no arguments. Build the card in `__init__(self) -> None`. Never inject a rail, agent, session or workspace into the constructor.
- Set both `ToolCard.id` and `ToolCard.name` explicitly. Prefer the same snake_case value for both.
- Explain the trigger in `description` so the model can select the tool during ordinary conversation. Mention any required companion skill.
- Always supply a valid JSON Schema with `"type": "object"`. For a tool without parameters use `input_params={"type": "object", "properties": {}}`. Never omit the schema, pass an empty dictionary or set the type to null.
- Give each property a type and description. List mandatory parameters in `required`.
- Catch exceptions in `invoke` and return a failure dictionary. If actual data is unavailable, signal the fallback explicitly with a field such as `estimated: true` or `source: "estimated"`, or return an error.

## Files and output

- Accept the destination explicitly as input, for example `output_dir`. Only write to the user's requested directory or the current project directory. Never infer an output location. Package resources are read-only inputs such as templates and media.
- Before reporting success, verify that the file exists, `size_bytes > 0` and its actual format matches its extension. Return `path` or `absolute_path`, `exists`, `format` and `size_bytes`.
- For missing dependencies, write failures or invalid formats, return `success=false` and a clear error. Never present JSON, Markdown or plain text as a PPTX, DOCX or PDF.

## Working with a skill

Keep distinct actions in the tool. Leave complex workflow decisions to the skill. Declare both `skills[]` and `tools[]` in the manifest when paired. Document triggers and tool call order in the skill.

## Working with a rail

A rail observes lifecycle events and maintains state. A tool queries that state and returns structured results with stable fields.

- Share state through a session-specific file. Never scan `agent.rails` or read fields from a rail instance.
- Get the session ID with `kwargs["session"].get_session_id()`. Use `get_workspace()` as the state root and report an error if it is unavailable. Keep sessions separate. Write atomically with a temporary file and `os.replace`.
- Use module globals only for disposable caches. The state file is authoritative.

## Key constraints

1. Import the tool classes with `from openjiuwen.core.foundation.tool import Tool, ToolCard`.
2. Use PascalCase for the class and snake_case for the filename. The manifest's `tools[].class` must match the class name exactly.
3. Catch exceptions in `invoke` and return a failure dictionary. Do not let exceptions propagate to the caller.

## Code quality

Follow `@references/code-quality.md` for Python code.
