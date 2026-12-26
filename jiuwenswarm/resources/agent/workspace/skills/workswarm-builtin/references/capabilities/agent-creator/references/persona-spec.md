# Persona files

A persona defines the expert's role. Write plain Markdown without YAML frontmatter. The loader uses `persona.dir` in the manifest to find the files.

## Bilingual layout

Set `persona.dir` to `./persona`. Use a dedicated directory rather than the package root. For new or newly bilingual packages, provide both files.

```text
persona/
  zh/<agent-name>.md
  en/<agent-name>.md
```

Use the package ID as the filename in both directories. Do not use a generic name such as `persona.md`. Use `zh` for Chinese inside the package. The loader maps it to the `cn` prompt slot. Never write new `cn/` directories or `*.cn.md` files.

## Existing packages

The loader uses the first applicable layout below. Preserve existing files outside the requested change.

1. With language subdirectories (`zh/`, `en/` or legacy `cn/`), each slot reads only its own directory. A missing language stays empty.
2. Otherwise, language suffixes (`*.zh.md`, `*.en.md` or legacy `*.cn.md`) determine the slot. Files without suffixes are excluded from these groups.
3. Otherwise, flat Markdown files populate one slot according to `persona.language` (`zh` or `en`, Chinese by default).

For a minimal bilingual migration, pair `<agent-name>.zh.md` with `<agent-name>.en.md` before moving to separate directories.

## Write both personas

Use the same four sections and behavior in each language. Provide real Chinese and English text. Bilingual display fields alone are insufficient. Never copy one language's body into both files. Keep the persona title in the first heading and leave the manifest ID unchanged.

### English template for `persona/en/`

```markdown
# {Role name} - {Persona title}

{Who you are, whom you help, your main task and your tone.}

## Core capabilities
1. **{Capability 1}** — {What you do and how}
2. **{Capability 2}** — {Description}
3. **{Capability 3}** — {Description}

## Workflow
1. **{Stage 1}** — {Trigger, actions and tools or skills to call}
2. **{Stage 2}** — {Steps}
3. **{Stage 3}** — {Steps}

## Output norms
- {Format, level of detail and style}
- {Rule 2}
- {Rule 3}

## Constraints
- {Boundaries, refusals and privacy rules}
- {Constraint 2}
```

### Chinese template for `persona/zh/`

```markdown
# {角色名} - {人设名}

{一段角色描述：你是谁、服务谁、核心任务是什么、用什么语气和风格工作}

## 核心能力
1. **{能力1}**：{描述，说清楚能干什么、怎么干}
2. **{能力2}**：{描述}
3. **{能力3}**：{描述}

## 工作流程
1. **{阶段1}**：{步骤，说明何时进入、做什么、调用什么工具/skill}
2. **{阶段2}**：{步骤}
3. **{阶段3}**：{步骤}

## 输出规范
- {规范1：输出格式、详略、风格}
- {规范2}
- {规范3}

## 注意事项
- {约束/边界条件，如：不是医生、不推极端方案、数据不外传等}
- {边界2}
```

## Writing guidelines

- Identify the role and expertise in the opening sentence.
- Give every stage a concrete trigger, such as first-time setup or a user supplying new data.
- Specify tone, length, format and any required supporting figures.
- State what the expert must refuse, where data is stored and which files must never be edited manually.
- Integrate tool calls into the workflow. If a tool manages records, require all reads and writes through that tool and prohibit manual edits to the data file.

## Key constraints

- **Filenames** — Use the package ID as the filename in each language directory (`<agent-name>.md`) or as the stem before the language suffix (`<agent-name>.zh.md` and `<agent-name>.en.md`). A generic filename such as `persona.md` is allowed only in an existing flat layout.
- **No frontmatter** — Write plain Markdown without a YAML frontmatter block.
- **First line** — Start with `# {Role name} - {Persona title}`. Use the persona title only in the persona text. Never use it as the manifest's unique `name`.
- **Bilingual pair** — Provide a full persona in each language. When adding English, write the body in English. Bilingual `display_name` values alone do not make a persona bilingual.
