# Agent template manifest

The loader uses `manifest.json` to locate the expert's components. The expert list and details page use the display fields.

## Top-level fields

Every field below is required except `skills`, `tools` and `rails`. For bilingual objects, supply both `en` and `zh`.

| Field | Type | Requirement |
| --- | --- | --- |
| `version` | string | Start at `"1.0.0"`. Leave updates to `register_template.py --bump`. |
| `package_type` | string | Always `"agent_template"`. |
| `name` | string | Unique kebab-case ID identical to the package directory name. |
| `description` | string | One sentence describing the expert. |
| `persona` | object | Use `{"dir": "./persona"}`. |
| `skills` | array | One entry per skill, e.g. `{"dir": "./skills/<name>", "mode": "all"}`. |
| `tools`, `rails` | arrays | See the component entries below. |
| `display_name` | bilingual object | Expert title in the list and details page. |
| `display_description` | bilingual object | Describe the capabilities. Aim for 40–50 Chinese characters in `zh`. A length warning alone does not block registration. |
| `category` | string | One category identifier for list filtering. |
| `avatar` | string | Always `""`. Do not create an `avatars/` directory. |
| `source` | string | Always `"local"`. |
| `default_init_input` | bilingual object | First conversation prompt. Must match `quick_inputs[0]` exactly in both languages. |
| `tags` | array of bilingual objects | Exactly three areas of expertise. |
| `quick_inputs` | array of bilingual objects | Exactly three suggested prompts. |

Declare only paths that exist in the package. Omit each unused component field entirely, including its empty array. Never generate or declare `agent_card`, `model`, `mcps` or `subagents`.

## Tool and rail entries

Each entry needs all four fields. The loader uses `file` and `class`. The details page uses the two display fields for the capability card.

| Field | Value |
| --- | --- |
| `file` | Package-relative file path such as `tools/<name>_tool.py` or `rails/<name>_rail.py`. |
| `class` | PascalCase class name exactly as defined in the Python file. |
| `display_name` | Bilingual title. Prefer the `ToolCard.name` or the rail's logical name. |
| `display_description` | One sentence in each language explaining what the component does. |

```json
{
  "file": "tools/content_analyzer_tool.py",
  "class": "ContentAnalyzer",
  "display_name": { "en": "content_analyzer", "zh": "content_analyzer" },
  "display_description": {
    "en": "Analyzes copy metrics: word count, reading time, keyword density, and title scoring.",
    "zh": "内容分析工具：统计字数与阅读时长、评估关键词密度与标题评分。"
  }
}
```

Do not put `display_name` or `display_description` in a `skills[]` entry. The skill card uses `name` and `description` from that skill's `SKILL.md` frontmatter.

## Category

Choose one identifier. Use `Others` if none applies.

| Identifier | Typical use |
| --- | --- |
| `Design` | Content creation, visual design, copywriting and planning |
| `Engineering` | Coding, architecture and engineering productivity |
| `Life` | Health, daily life and personal growth |
| `IndustryConsultant` | Specialist advice such as career coaching, legal or financial guidance |

## Minimal manifest

The initializer creates the display fields and persona skeleton with `[TODO]` placeholders. Replace all placeholders before validation. Add optional components only after creating their files. Replace the first prompt and the initial prompt with exactly the same text for each language.

```json
{
  "version": "1.0.0",
  "package_type": "agent_template",
  "name": "{agent-name}",
  "description": "{One-sentence description}",
  "persona": {
    "dir": "./persona"
  },
  "display_name": {
    "en": "{EN display name}",
    "zh": "{中文展示名}"
  },
  "display_description": {
    "en": "{EN description}",
    "zh": "{中文描述，建议 40-50 字}"
  },
  "category": "{category}",
  "avatar": "",
  "source": "local",
  "default_init_input": {
    "zh": "{中文引导语}",
    "en": "{English prompt}"
  },
  "tags": [
    { "en": "{Tag1 EN}", "zh": "{标签1}" },
    { "en": "{Tag2 EN}", "zh": "{标签2}" },
    { "en": "{Tag3 EN}", "zh": "{标签3}" }
  ],
  "quick_inputs": [
    { "en": "{English prompt}", "zh": "{中文引导语}" },
    { "en": "{Prompt2 EN}", "zh": "{提示词2}" },
    { "en": "{Prompt3 EN}", "zh": "{提示词3}" }
  ]
}
```

## Key constraints

1. Set `name` to the exact package directory name.
2. Declare only existing paths in `skills`, `tools` and `rails`. Omit each unused field entirely. Never set it to `[]`.
3. For both `zh` and `en`, `default_init_input` must match `quick_inputs[0]` character for character in that language.
4. Replace every `[TODO]` placeholder before validation.
