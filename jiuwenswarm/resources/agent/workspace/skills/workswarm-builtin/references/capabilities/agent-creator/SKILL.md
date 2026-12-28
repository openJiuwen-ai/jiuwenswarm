---
name: agent-creator
description: >-
  Create a JiuwenSwarm agent template package from a plain-language request or update an existing custom expert.
  Use this skill whenever the user asks to build an agent, create an expert, or change a custom expert's behavior.
  This includes requests such as "create agent template", "scaffold agent", "modify expert", and "update expert".
description_cn: |
  Agent 模板包的创建与更新器：从自然语言创建可被 JiuwenSwarm 加载的 agent 模板包，或在同一流程的 update mode 下修改已有自定义专家。
  触发词：创建 agent模板包、创建模板包、生成 agent 模板、新建 agent、做一个 agent、create agent template、建一个专家、做一个专家、agent 脚手架、scaffold agent、修改专家、编辑专家、更新专家、调整专家、modify expert、update expert。当用户说「帮我做一个能 XX 的 agent」「创建一个 XX 专家」「改一下 XX 专家」「更新已有专家」时，务必使用本 skill。
---

# Create or update a JiuwenSwarm agent template

> **Before you start**, read this entire SKILL.md file. Follow every constraint, step and referenced instruction. Never act on an excerpt alone.

Turn the user's request into an agent template package that JiuwenSwarm can discover and load as an expert.

Use the conversation language for questions, progress updates and the final report. Explain script diagnostics in that language and preserve identifiers, paths and status codes. Keep both language versions of the expert's display fields and personas regardless of the conversation language.

## 1. Package layout

```text
<agent-name>/
├── manifest.json               # Required
├── README.md                   # Required
├── persona/
│   ├── zh/<agent-name>.md      # Required, in Chinese
│   └── en/<agent-name>.md      # Required, in English
├── skills/<name>/SKILL.md      # Optional
├── tools/<name>_tool.py        # Optional
└── rails/<name>_rail.py        # Optional
```

The scripts resolve the workspace from the installed skill's location. See `scripts/workspace_paths.py` for the environment fallbacks. Use the resolved paths in the current workspace.

- Create and edit custom experts only in `<workspace>/plugins/agent_templates/local/<agent-name>/`.
- Treat `<workspace>/plugins/agent_templates/built_in/<agent-name>/` as read-only. Never modify a built-in package.

## 2. Workflow

Choose the mode and confirm the request. Initialize new packages only. Then fill in or edit the package, validate it and register it, in that order.

Run the commands below from the current workspace, outside the installed skill directory. Use the absolute path to the skill for `<skill_dir>`. The `-B` flag avoids writing Python bytecode into the skill directory.

### Step 1. Confirm the request

#### 1.1 Choose a mode

Determine the mode from the user's intent before asking questions or taking action.

- Use `update` when the user explicitly wants to modify, edit, update or adjust an existing expert.
- Use `create` for requests to build a new expert.

If the intent is unclear from the conversation, ask whether to create a new expert or edit an existing one. Wait for confirmation before proceeding.

If `local/<agent-name>/` already exists during creation, stop and ask whether to update that expert or create one with a different name. To adapt a built-in expert, create a derived local package with a new name.

#### 1.2 Gather details for `create`

Establish all three items in **both Chinese and English**.

1. The agent template's display name.
2. The expert's role and area of expertise.
3. Detailed descriptions of three to five core capabilities.

If any detail is missing or unclear, ask for it and wait for confirmation. Propose bilingual wording when useful. Ask about the desired behavior and choose the implementation components yourself.

#### 1.3 Locate the expert and confirm the scope for `update`

1. Identify the package ID `<agent-name>` in kebab-case.
2. Locate `local/<agent-name>/`. If it is missing, stop and ask the user to check the name under My Experts in the agent center or confirm that they want to create a new expert.
3. Read the existing `manifest.json`, personas and any files under `skills/`, `tools/` and `rails/`.
4. Confirm exactly what should change, including display fields, persona text or components to add or remove.

See section 4 and `references/manifest-spec.md` for identity and display fields. If the user wants to rename the package, explain that its ID cannot change in place. Use `create` with a new ID.

### Step 2. Initialize the package for `create` only

**For `update`, skip this step and go directly to step 3.** Never reinitialize an existing package.

Use a kebab-case ID for `<agent-name>`. It must match the directory name and the top-level `name` in `manifest.json`.

```bash
python3 -B <skill_dir>/scripts/init_template.py <agent-name>
```

The script creates the package, prints its path and leaves `[TODO]` placeholders for step 3. Do not create the directory manually or override its location.

### Step 3. Fill in or edit the package

Read and follow `@references/fill-package.md`.

- For `create`, complete the entire package and replace all placeholders.
- For `update`, edit only what the user confirmed. Preserve unrelated files and fields. When adding a tool, also update the workflow in both personas to specify when to call it and in what order.
- In either mode, update `manifest.json` whenever you add or remove a skill, tool, rail or persona.

### Step 4. Validate in both modes

Run the following command with the Python interpreter from the JiuwenSwarm environment.

```bash
python3 -B <skill_dir>/scripts/validate_template.py <agent-name>
```

The validator checks package quality (L0), static structure (L1) and actual hot loading (L2), in order. **Register only after the validator reports `RESULT: PASS`.** If L2 fails or is skipped, stop before registration. Warnings marked `!` do not block registration when the result is PASS. Do not rerun validation solely for warnings.

### Step 5. Register in both modes

Run only the command for the selected mode.

```bash
# create
python3 -B <skill_dir>/scripts/register_template.py <agent-name>

# update
python3 -B <skill_dir>/scripts/register_template.py <agent-name> --bump
```

Registration adds or updates the entry in `marketplace.json` and sets `installed=true`. For an already installed expert, `--bump` increments the patch version in `manifest.json`. The task is complete only after registration succeeds.

## 3. Report the result

After successful registration, give the user the following information.

1. **Overview** — package name, category, core capabilities or a summary of changes, and tags.
2. **Location** — the path printed by the initializer for `create`, or the existing `local/<agent-name>/` path for `update`.
3. **Suggested prompts** — two or three questions suited to this expert.
4. **How to use it** — for a new expert, find it in the agent center, start a new chat and equip it. An updated expert stays available for chat. Suggest retrying the changed behavior or starting a new chat to load the new version.

## 4. Rules for every package

1. Edit only local packages. Never initialize or rewrite an entire package during an update. Built-in packages are read-only.
2. Preserve the package directory name, top-level manifest `name`, persona filenames and `source`.
3. Generate only skills, tools, rails and personas as components. Never create MCP configurations or connectors. Do not declare `mcps` in the manifest.
4. Follow `references/manifest-spec.md` for component declarations, prohibited fields and display fields. Never copy this skill's `references/` directory into the package.
5. Always validate before registering. Both modes require `RESULT: PASS` from `validate_template.py` before running `register_template.py`.

## References

- `references/fill-package.md` — package creation and partial updates
- `references/manifest-spec.md` — manifest structure and fields
- `references/persona-spec.md` — persona templates
- `references/skill-spec.md` — skill templates
- `references/tool-spec.md` — tool structure
- `references/rail-spec.md` — rail structure
- `references/code-quality.md` — Python quality guidelines for tools, rails and scripts
