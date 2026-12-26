# Step 3. Complete or update the expert package

Work in `plugins/agent_templates/local/<agent-name>/`. Confirm the core capabilities for a new expert or the scope of changes for an existing expert. Choose the implementation yourself. Do not ask the user to choose between a tool and a rail.

- **Create** — after initialization, complete sections 1 through 4 in order.
- **Update** — skip section 1. Edit only the agreed fields and files. Follow sections 2 through 4 for capability changes. When adding a tool, update the workflow in both personas. Never regenerate the whole package.

## 1. Complete the required files (create only)

Replace all `[TODO]` placeholders. Use the same package ID for the directory, manifest name and persona filenames.

| File | What to write |
| --- | --- |
| `manifest.json` | Follow `@references/manifest-spec.md`. Fill in all display fields, including `display_name` and `category`. Set `avatar` to `""`. Omit `agent_card`, `model`, `mcps` and `subagents`. |
| `README.md` | Describe the expert's actual capabilities and how to use them. |
| `persona/zh/<agent-name>.md` | Write the four sections in Chinese. Explain how the workflow delivers each capability. Follow `@references/persona-spec.md`. |
| `persona/en/<agent-name>.md` | Write the same four sections in English. Never reuse the Chinese text for the English persona. |

## 2. Choose components for each capability

Use the simplest implementation that meets the requirement. If the persona alone can handle the conversation, select `none`. Otherwise, consider each capability separately. Combine components when needed.

| Requirement | Component | How it works |
| --- | --- | --- |
| Domain knowledge, standards, templates, examples, acceptance criteria or decision procedures | Skill | A `skills/<name>/SKILL.md` file supplies instructions and a workflow without requiring Python. |
| A discrete action the agent chooses to perform, such as generating a file, using a library, accessing a database or calling an API or CLI | Tool | A `Tool` subclass describes when to call it in a `ToolCard` and performs the action through `invoke` or `stream`. |
| Intercepting behavior, auditing, periodic checks, accumulating state, injecting prompts or processing tool calls before or after execution | Rail | A `DeepAgentRail` subclass responds to lifecycle hooks. |

Use a skill for guidance without runtime code. If code is required, use a rail for interception or passive background logic and a tool for an action the agent must initiate.

- File generation, external library calls, API or CLI wrappers and other explicit actions require a tool. A simple action may need only a tool.
- Include a skill when the task requires domain rules, examples, templates, workflows or acceptance criteria. Do not add a tool just to convey knowledge.
- Add a rail only for lifecycle behavior. A rail cannot replace an action the agent must be able to call.
- Complex file generation often combines a skill for planning with a tool for execution. Scheduled checks with an on-demand query may combine a rail and a tool.

## 3. Implement and check the chosen components

Use an English kebab-case ID for the capability. Follow the corresponding specification for component filenames and implementation.

| Component | Destination | Specification |
| --- | --- | --- |
| Skill | `skills/<name>/` | `@references/skill-spec.md` |
| Tool | `tools/<name>_tool.py` | `@references/tool-spec.md` |
| Rail | `rails/<name>_rail.py` | `@references/rail-spec.md` |
| None | No additional files | Skip this step |

Follow the path rules in each specification. Tools and rails must not invent their own output or state roots.

Check the syntax of each newly generated Python file under `tools/` and `rails/`. Fix errors before continuing.

```bash
python -c "import ast; ast.parse(open(r'<file>', encoding='utf-8').read())"
```

## 4. Update the manifest

Declare only components present on disk after all additions and removals. Omit unused arrays entirely. See `@references/manifest-spec.md`.

- For a new expert, set `version` to `1.0.0`. For an update, never edit the version manually. Step 5 uses `register_template.py --bump` to increment the patch version for an installed expert.
- Each `skills[]` entry uses `{"dir": "./skills/<name>", "mode": "all"}`.
- Every `tools[]` and `rails[]` entry needs both display fields in addition to `file` and `class`.

```json
{
  "file": "tools/<name>_tool.py",
  "class": "<PascalCase>",
  "display_name": { "en": "<tool_or_rail_id>", "zh": "<tool_or_rail_id>" },
  "display_description": {
    "en": "<one-line description>",
    "zh": "<一句用途说明>"
  }
}
```
