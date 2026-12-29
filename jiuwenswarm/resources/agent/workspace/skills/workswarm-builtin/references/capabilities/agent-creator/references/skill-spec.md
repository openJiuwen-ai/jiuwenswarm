# Skills in an expert package

Create one directory per skill under `<agent-name>/skills/<skill-name>/`. The required entry point is `SKILL.md`, with that exact capitalization.

## Design

Follow the skill-creator principles. Choose a specific name and description that tell the agent when to use the skill. Avoid generic labels such as “office extension” or “request handling”.

Keep the main instructions short and actionable. Include only the workflow, domain rules, examples and acceptance criteria needed to complete the task. Keep long lookups, brand guidelines, layout rules, API documentation and case studies in `references/`. Store presentation templates, brand assets, fonts, images and sample files in `assets/`. Omit unrelated documentation such as installation guides, README files and changelogs from the skill directory.

```text
skills/<skill-name>/
├── SKILL.md           # Required
├── scripts/           # Optional executable scripts
│   └── xxx.py
├── references/        # Optional material loaded on demand
│   └── xxx.md
└── assets/            # Optional templates, media and samples
```

## Frontmatter

```yaml
---
name: meeting-actions
description: Extract action items, owners and deadlines when the user supplies meeting notes.
---
```

- Set `name` explicitly to the kebab-case directory name. Do not rely on a filename fallback.
- Write a `description` that specifies both the action and when to trigger it.
- `version`, `author`, `tags` and the `allowed_tools` allowlist are optional.
- Do not declare `tools` in the frontmatter. The system assigns permissions.

## Body template

```markdown
# {Skill title}

## Goal

{Describe the outcome and the most important success criteria.}

## Workflow

### 1. {Step name}

- {Action}
- {Constraint}
- {Decision condition}

For details, read `references/{name}.md`.
For deterministic processing, run `scripts/{name}.py`.

### 2. {Step name}

{Next actions in execution order.}

## Decision rules

- When {condition A}, do {action A}.
- When {condition B}, do {action B}.
- Prefer {option X} unless {exception}.

## Output requirements

- {Output format}
- {Required information}
- {Quality criteria}

Use `assets/{template}` for fixed deliverables.
```

Include only decisions that affect the outcome. Point to detailed material with `@references/xxx.md`. When a tool is required, specify when to call it, the call order and prohibited actions. Do not simulate code execution in the instructions. Scripts must run directly with `python3 scripts/xxx.py` and meet `@references/code-quality.md`.

## Key constraints

1. Name the entry file `SKILL.md` with exactly this capitalization.
2. Set `name` to the exact skill directory name.
3. State when to trigger the skill in `description`. A generic capability label is insufficient.
4. Keep long lookup tables out of the main instructions. Link to details with `@references/xxx.md`.
5. Scripts must run directly with `python3 scripts/xxx.py` and follow `@references/code-quality.md`.
6. Omit README files, installation guides, changelogs and other documents unrelated to running the skill.
