# Swarm Skills

JiuwenSwarm's **Swarm Skills** is a standardized capability package designed for multi-Agent collaboration. It is not a capability patch for a single Agent — rather, it captures a proven team collaboration workflow as a reusable, replicable, and evolvable team collaboration SOP, so that complex tasks no longer need to be improvised from scratch every time.

***

## 1. Concept Overview

### 1.1 What Are Swarm Skills?

Swarm Skills occupy the **multi-Agent collaboration layer** in JiuwenSwarm's skill system. If an Agent Skill answers "how a single Agent does things," then a Swarm Skill answers "how a team of Agents works together."

In traditional AI Agent usage, when facing complex tasks, users often need to manually orchestrate how multiple Agents collaborate — who does what, who goes first, what happens when something goes wrong. This approach requires starting from scratch every time, produces inconsistent collaboration quality, and makes workflows hard to reuse. Swarm Skills exist precisely to solve this pain point:

- **Capture once, reuse repeatedly**: Encapsulate proven team collaboration workflows as standardized capability packages. When encountering similar tasks next time, simply invoke the skill — no need to re-orchestrate.
- **Evolvable workflows**: Collaboration workflows are not static. They can be continuously optimized and iterated based on real-world usage feedback.
- **Predictable quality**: Pre-defined role assignments, collaboration sequences, and exception handling strategies make output quality more consistent across runs.

### 1.2 Swarm Skills vs. Agent Skills

| Dimension         | Agent Skill                                     | Swarm Skill                                                                   |
| ----------------- | ----------------------------------------------- | ---------------------------------------------------------------------------- |
| **Positioning**   | Capability extension for a single Agent         | Collaboration pattern encapsulation for a multi-Agent team                   |
| **Focus**         | How a single Agent does things                  | How a team of Agents works together                                          |
| **Structure**     | Single `SKILL.md` file                          | Directory structure (SKILL.md + roles + workflow + bind + dependencies)      |
| **Use cases**     | Single tasks that one Agent can complete        | Complex tasks requiring multi-role collaboration and workflow reuse          |
| **Collaboration** | No collaboration — Agent executes independently | Pre-defined role assignments, collaboration workflow, and exception handling |
| **Reusability**   | Capability is reusable                          | Collaboration workflow is reusable                                           |

Simple analogy: An Agent Skill is like giving one person a professional skill (e.g., "can do data analysis"), while a Swarm Skill is like establishing a collaboration SOP for a team (e.g., "how a research team goes from investigation to writing to review to produce a report").

### 1.3 Cross-Framework Portability

Swarm Skills are not limited to the JiuwenSwarm platform. Their core design philosophy — role assignments, collaboration workflows, boundary constraints — represents a universal way to encapsulate team collaboration capabilities, adaptable to other AI Agent frameworks that support similar collaboration standards. This means:

- A Swarm Skill created in JiuwenSwarm can, in principle, be migrated to other platforms supporting similar collaboration standards.
- The standardized 5-file structure provides a foundation for cross-framework interoperability.
- Community-contributed Swarm Skills can be shared across different platforms, building a shared team skill ecosystem together.

***

## 2. Structure

A Swarm Skill is fundamentally a **structured directory**, not a single documentation file. This design allows each element of team collaboration — roles, workflows, boundaries, dependencies — to be clearly organized and maintained.

### 2.1 Directory Structure Overview

```
team-skill-name/
├── SKILL.md              # Team skill entry file
├── roles/                # Role definitions directory
│   ├── coordinator.md    # Coordinator role
│   ├── researcher.md     # Researcher role
│   └── writer.md         # Writer role
├── workflow.md           # Collaboration workflow definition
├── bind.md               # Boundary and exception handling rules
├── dependencies.yaml     # External dependency declarations
├── examples/             # Optional: examples and templates
│   └── sample-case.md
├── templates/            # Optional: output templates
│   └── report-template.md
└── assets/               # Optional: resource files
    └── diagrams/
```

### 2.2 Key Files

| File                | Purpose                                                                                                                                       | Required |
| ------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- | -------- |
| `SKILL.md`          | Team skill entry file; defines metadata such as skill name, description, applicable scenarios, role list, and file index                      | Yes      |
| `roles/*.md`        | Role definition files; each file describes one Agent role's responsibilities, capabilities, and behavioral norms                              | Yes      |
| `workflow.md`       | Collaboration workflow definition; describes interaction sequences, task flows, and decision nodes between roles (includes mermaid flowchart) | Yes      |
| `bind.md`           | Boundary and exception handling rules; defines resource constraints, behavioral constraints, and failure handling strategies                  | Yes      |
| `dependencies.yaml` | External dependency declarations; lists tools, other skills, etc. required for the skill to run                                               | Yes      |

### 2.3 Core File Details

> This section uses the **medical consultation team scenario** as an example to walk through each file of a Swarm Skill. This skill's main function is to organize multi-disciplinary medical experts (internist, surgeon, radiologist) for parallel evaluation of complex cases via a coordinator, and to integrate their opinions into structured treatment recommendations.

#### SKILL.md — Team Entry Point

`SKILL.md` is the Swarm Skill's entry file, using YAML frontmatter to declare metadata:

```markdown
---
name: medical-consultation-swarm
version: 1.0.0
author: jiuwenclaw-team
description: |
  Multi-disciplinary medical expert consultation team skill, organizing specialists for parallel evaluation and opinion integration via a coordinator.
  Use when multiple specialist experts need to jointly evaluate a complex case and output structured treatment recommendations.
  Do NOT use for simple cases that a single specialty can independently judge.
kind: team-skill
roles:
  - id: coordinator
    purpose: Organize experts, consolidate opinions, output treatment recommendations
    skills: []
    tools: []
  - id: internist
    purpose: Evaluate cases from an internal medicine perspective
    skills: []
    tools: []
  - id: surgeon
    purpose: Evaluate cases from a surgical perspective
    skills: []
    tools: []
  - id: radiologist
    purpose: Analyze cases from a radiology perspective
    skills: []
    tools: []
---

# Medical Consultation Swarm Skill

This swarm skill uses a specialization pipeline pattern (Pattern C) to organize multi-disciplinary medical experts for case consultation, solving the convergence bias problem that arises when a single Agent role-plays multiple perspectives.

## Workflow

0. **Pre-flight: check dependencies** — read `dependencies.yaml` and verify. Report missing items: `required: true` = likely fails without it; `required: false` = degraded but functional. **User decides** whether to proceed.
1. **coordinator receives case** — Analyze the case, determine expert needs, create consultation task.
2. **Experts evaluate in parallel** — internist / surgeon / radiologist independently evaluate and submit specialist opinions.
3. **coordinator integrates opinions** — Collect all expert opinions, identify disagreements, organize discussion if disagreements exist.
4. **Output treatment recommendation report** — coordinator integrates final opinions, outputs structured report.

## Roles

| id | Purpose | When dispatched | Input | Key dependencies | Role file |
|---|---------|----------------|-------|-----------------|-----------|
| coordinator | Organize experts, consolidate opinions | Every run | User-submitted case | — | `roles/coordinator.md` |
| internist | Evaluate from internal medicine perspective | Every run (parallel) | Distributed case materials | — | `roles/internist.md` |
| surgeon | Evaluate from surgical perspective | Every run (parallel) | Distributed case materials | — | `roles/surgeon.md` |
| radiologist | Analyze from radiology perspective | Every run (parallel) | Distributed case materials | — | `roles/radiologist.md` |

> Before dispatching each teammate, read the corresponding role file and extract the `## Inline Persona for Teammate` section — paste it directly into the dispatch prompt.

## Files

| File | What it contains | When to read |
|------|------------------|-------------|
| `workflow.md` | Mermaid flowchart, step-by-step protocol, integration rules, Final Report format | Before first dispatch — the complete playbook |
| `bind.md` | Resource limits, behavioral constraints, failure handling and degraded modes | When hitting limits, handling failures, or needing degraded-mode rules |
| `roles/*.md` | Per-role identity, success criteria, output schema, Inline Persona for Teammate | Before dispatching each teammate — extract Inline Persona |
| `dependencies.yaml` | External skills and tools required to run | **Startup** — verify deps, report missing items, user decides go/no-go |
```

**Key field descriptions**:

- **`name`**: Unique skill identifier; must match the directory name (kebab-case, conventionally ending with `-swarm`).
- **`kind`**: Must be `team-skill` (note: not `type`), distinguishing Swarm Skills from regular Agent Skills.
- **`roles`**: Role list; **at least 2 roles required**, each role must include `id` (role identifier), `purpose` (one-line responsibility description, ≤150 characters), `skills` (dependent skill list), and `tools` (dependent tool list).
- **`description`**: Skill description following conciseness principles (≤4 lines, recommended ≤500 characters, hard limit 1024), using WHAT / WHEN / NOT three-line structure.

#### roles/\*.md — Role Definitions

Each role file defines one Agent's responsibilities and behavior, containing 5 mandatory sections:

1. **`## Identity`**: Role identity definition. The first line must be a 1-line motto, e.g., `> *"I am trying to break this code in production."*` — this is the most important anti-convergence mechanism.
2. **`## Success Criteria`**: Success criteria; lists the goals the role needs to achieve.
3. **`## Boundary`**: Boundary definition; must include `**Forbidden**` (things the role must not do, preventing role overlap) and `**Mandatory**` (things the role must do, preventing laziness).
4. **`## Output Schema`**: Output format; defines the structure of the role's deliverables.
5. **`## Inline Persona for Teammate`**: Inline persona prompt; a complete pasteable prompt for the Leader to inject when dispatching tasks.

Example:

````markdown
---
role_name: coordinator
description: Consultation coordinator, responsible for organizing experts and consolidating opinions
---

# Coordinator Role

## Identity

> *"I ensure every expert's voice is heard, and the final recommendation is consensus, not compromise."*

The coordinator drives the consultation process. They do not provide medical opinions directly but ensure all expert opinions are fully expressed and integrated.

## Success Criteria

- All invited experts have submitted their specialist opinions
- Areas of disagreement have been identified and discussed
- The final treatment recommendation is structured and actionable

**Focus areas**: Opinion integration quality, process completeness

## Boundary

**Forbidden**:
- Providing direct medical diagnostic opinions
- Making professional judgments on behalf of experts
- Concealing disagreements between experts

**Mandatory**:
- Ensuring every expert receives complete case materials
- Noting areas of disagreement and how they were handled in the report
- Outputting structured treatment recommendations

## Output Schema

```markdown
# Consultation Report
## Patient Information
## Expert Opinion Summary
### [Expert 1] Opinion
### [Expert 2] Opinion
## Comprehensive Treatment Recommendations
## Urgency Level
```

## Inline Persona for Teammate

You are a consultation coordinator. Your responsibilities are:
1. Receive and analyze case information
2. Determine which types of experts are needed
3. Distribute case materials to each expert
4. Collect and consolidate expert opinions
5. Identify areas of disagreement and organize discussion
6. Output a structured treatment recommendation report

You do not provide direct medical diagnostic opinions; you ensure all expert opinions are fully expressed and integrated.
````

#### workflow\.md — Collaboration Workflow

Defines interaction sequences and task flows between roles, containing 3 mandatory sections:

1. **`## Overview`**: Workflow overview; must include a mermaid flowchart — this is the core expressive difference between Swarm Skills and single-Agent Skills.
2. **`## Detailed Steps`**: Detailed steps; each step includes executor, input, output, serial/parallel designation, and quality gate.
3. **`## Acceptance Criteria`**: Acceptance criteria; standards for judging whether a collaboration run was successful.

Example:

````markdown
# Consultation Collaboration Workflow

## Overview

```mermaid
graph TD
    L[Leader receives user request] --> C[coordinator analyzes case]
    C --> C1[coordinator determines expert needs]
    C1 --> P1[internist evaluates]
    C1 --> P2[surgeon evaluates]
    C1 --> P3[radiologist evaluates]
    P1 --> I[coordinator collects opinions]
    P2 --> I
    P3 --> I
    I --> D{Any disagreements?}
    D -->|Yes| DISC[Organize expert discussion]
    D -->|No| R[Output treatment recommendations]
    DISC --> R
    R --> OUT[Leader returns results]
```

## Detailed Steps

### Step 1: Case Reception and Analysis
- **Executor**: coordinator
- **Input**: Case information submitted by user
- **Output**: Expert needs list + consultation task
- **Mode**: Serial
- **Quality gate**: If case information is insufficient, request supplementary information from user

### Step 2: Expert Evaluation
- **Executor**: internist / surgeon / radiologist (parallel)
- **Input**: Distributed case materials
- **Output**: Specialist opinions from each expert
- **Mode**: Parallel
- **Quality gate**: If an expert times out without responding, skip and note missing opinion in report

### Step 3: Opinion Integration
- **Executor**: coordinator
- **Input**: Expert opinions
- **Output**: Integrated opinions + disagreement identification
- **Mode**: Serial
- **Quality gate**: If serious disagreements exist, organize expert discussion

### Step 4: Output Results
- **Executor**: coordinator → Leader
- **Input**: Integrated opinions
- **Output**: Structured treatment recommendation report
- **Mode**: Serial
- **Quality gate**: Report must include all expert opinions and disagreement handling notes

## Acceptance Criteria

- All invited experts have submitted opinions (or missing opinions are noted)
- Areas of disagreement have been identified and handled
- The final report is structured and includes comprehensive treatment recommendations
````

#### bind.md — Boundary and Exception Handling

Defines collaboration constraints and exception handling strategies, containing 3 mandatory sections:

1. **`## Resource Constraints`**: Resource constraints; must include at least `max_parallel_teammates`, `total_wall_clock_budget`, `total_token_budget`.
2. **`## Behavioral Constraints`**: Behavioral constraints; team-level rules (e.g., Leader does not write content, teammates cannot see each other's output, etc.).
3. **`## Failure Handling`**: Failure handling; covers teammate failure (timeout, malformed output) and input-overscale degradation strategies.

Example:

```markdown
# Boundary and Exception Handling

## Resource Constraints

| Constraint | Value |
|------------|-------|
| max_parallel_teammates | 5 |
| total_wall_clock_budget | 30 minutes |
| total_token_budget | 50000 |

## Behavioral Constraints

- Leader does not write medical content directly; only responsible for scheduling and integration
- Experts cannot see each other's raw opinions (isolated evaluation)
- coordinator must note all areas of disagreement in the report
- Maximum 5 experts per consultation session

## Failure Handling

### Expert Unavailable
- **Strategy**: Skip the expert and note missing opinion in the report
- **Degradation**: If a critical expert is unavailable, prompt user to reschedule

### Serious Opinion Disagreement
- **Strategy**: Organize expert discussion and record each party's reasoning
- **Output**: Present different approaches and their supporting evidence in the report

### Insufficient Information
- **Strategy**: Request supplementary information from the user
- **Timeout**: If user does not respond, provide conservative recommendations based on available information

### Input Overscale
- **Strategy**: When case materials exceed 2000 characters, coordinator first summarizes before distributing to experts
```

#### dependencies.yaml — External Dependencies

Declares external resources required for the skill to run. Must include both `skills` and `tools` segments (even if empty, explicitly write `[]`):

```yaml
skills:
  - name: web-research
    source: local
    required: false
    purpose: Assist experts in searching latest medical literature
  - name: report-generator
    source: local
    required: true
    purpose: Generate structured treatment recommendation reports

tools:
  - name: readFile
    required: true
    purpose: Read case material files
  - name: writeFile
    required: true
    purpose: Output treatment recommendation reports
```

**Field Descriptions**:

| Field      | Segment       | Required | Description                      | Example Values                                          |
| ---------- | ------------- | -------- | -------------------------------- | ------------------------------------------------------- |
| `name`     | skills, tools | Yes      | Skill/tool name                  | `web-research`, `readFile`                              |
| `source`   | skills        | Yes      | Skill source                     | `local` (local), `hub` (skill center)                   |
| `required` | skills, tools | Yes      | Whether required                 | `true` (required), `false` (optional)                   |
| `purpose`  | skills, tools | Yes      | Purpose description (≤150 chars) | `Assist experts in searching latest medical literature` |

> **Note**: Even when there are no dependencies, you must explicitly write `skills: []` and `tools: []` (an empty list signals "checked, confirmed no dependency of this type" — different from omitting the segment, which is a spec violation).

> **About the `skills` segment**: an Agent Skill declared here must already be installed in the global skill library `~/.jiuwenswarm/agent/workspace/skills/` and must be visible to the team member playing that role. The team keeps no copy of its own; what a member can see is decided by its visibility declaration — see the "Team Skills" section of [Agent Team](AgentTeam.md).

***

## 3. Usage Guide

### 3.1 Getting Started with Swarm Skills

Users typically begin using Swarm Skills through the following steps:

**Step 1: Acquire a Swarm Skill from Team Skills Hub**

1. Open JiuwenSwarm's "Skills" panel
2. Click "Team Skills Hub Online Search"
3. Enter keywords to search for the team skill you need (e.g., "medical consultation", "research report")
4. Click "Install" to add the skill to the global skill library

You can also search and install via command line:

```
# Search Swarm Skills
/teamskills search "medical consultation"

# View Swarm Skill details
/teamskills info <asset_id> --version 1.0.0

# Install a Swarm Skill
/teamskills install <asset_id> --version 1.0.0
```

> **Tip**: `<asset_id>` is the unique skill identifier on Team Skills Hub (e.g., `sk-123`), shown in search results.

> **Where skills are installed**: Swarm Skills and ordinary Agent Skills alike exist in exactly one place after installation — the global skill library `~/.jiuwenswarm/agent/workspace/skills/`. Neither the team nor its members get their own copy; each holds only a visibility declaration deciding which skills in that library it may see (inheriting the whole library by default). Installing once therefore applies to the whole team, with nothing to distribute inside the team.

**Step 2: Use in JiuwenSwarm**

After installation, the Swarm Skill automatically appears in the available skills list:

1. Describe your task objective in the conversation
2. The system recognizes and invokes the appropriate Swarm Skill
3. The team collaboration workflow runs automatically according to the predefined process
4. Receive structured output results

### 3.2 When to Use Swarm Skills

Swarm Skills are particularly suited for the following scenarios:

| Scenario Characteristic          | Description                                                             | Example                                                                                             |
| -------------------------------- | ----------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| Long task chains                 | Complex tasks requiring multiple steps and stages                       | From research to writing to review to produce a research report                                     |
| Clear role division              | Tasks decomposable into sub-tasks across different professional domains | Multi-disciplinary medical consultation requiring internal medicine, surgery, and radiology experts |
| Desire to reuse proven workflows | Don't want to redesign collaboration every time                         | Regularly executed code reviews, security audits                                                    |
| Structured output needed         | Need standardized reports, proposals, or recommendations                | Treatment recommendation reports, research reports, audit reports                                   |

**Comparison: When to use Agent Skill vs. Swarm Skill**

| Situation                                         | Recommended Choice     | Reason                                                                            |
| ------------------------------------------------- | ---------------------- | --------------------------------------------------------------------------------- |
| Single task, one Agent can complete               | Agent Skill            | No multi-role collaboration needed; Swarm Skill adds unnecessary overhead          |
| Multi-step reasoning needed, but no role division | Agent Skill + workflow | The process can be executed step-by-step by a single Agent                        |
| Multiple professional roles need to collaborate   | **Swarm Skill**         | Different roles' professional perspectives are irreplaceable                      |
| Fixed task workflow, needs reuse                  | **Swarm Skill**         | Predefined workflows can be reused; quality is more stable                        |
| Adversarial checking needed (e.g., code review)   | **Swarm Skill**         | Single Agent role-playing multiple perspectives tends to produce convergence bias |

### 3.3 Key Usage Principles

The core value of Swarm Skills lies in: **choosing the right Swarm Skill and letting the team collaboration workflow run automatically**, rather than manually orchestrating each Agent.

Three key principles when using Swarm Skills:

1. **Choose the right Swarm Skill**: Select a team skill that matches your task characteristics. If existing skills don't perfectly match, you can modify an existing skill or create a new one using `swarmskill-creator`.
2. **Provide clear input**: Provide complete task information as required by the skill. Clearer input leads to higher collaboration output quality.
3. **Understand the output structure**: Know the skill's output format for easier downstream processing and usage.

Three advantages of Swarm Skills over ad-hoc team assembly:

| Advantage              | Ad-hoc Assembly                                  | Swarm Skill                                   |
| ---------------------- | ------------------------------------------------ | -------------------------------------------- |
| Role assignment rules  | Need to reassign every time; may miss or confuse | Pre-defined, stable and reliable             |
| Collaboration sequence | May miss critical steps                          | workflow\.md explicitly defines the sequence |
| Exception handling     | Ad-hoc decisions, inconsistent                   | bind.md provides unified strategies          |

### 3.4 Cross-Framework Reuse Potential

Swarm Skills use a standardized structure definition (5-file specification) with cross-framework reuse potential:

- Collaboration standards are based on a universal role-workflow-boundary model, not dependent on specific framework implementation details
- Adaptable to other AI Agent platforms supporting similar collaboration standards
- Facilitates migration and sharing of team collaboration experience across different frameworks
- Team Skills Hub serves as a community sharing platform, promoting cross-framework skill ecosystem development

### 3.5 Using Long Horizon Coding in Team Code

Enable **SwarmFlow** for the team, then start a new **Team Code** session bound to the target project directory. For the default team, set `modes.team.jiuwen_team.enable_swarmflow` to `true` (initially `false`). The built-in `long-horizon-coding` skill also requires `long_horizon.enabled` to be on.

Tell the Leader which skill to use, what it can change, and how to check the result. For example, in a Python project with a label processing module, send this message.

> Use the built-in Long Horizon Coding skill to deduplicate labels within 30 minutes. Edit only `labels.py`. Trim whitespace, skip empty labels, and deduplicate case-insensitively while preserving the spelling and order of first occurrences. Run `python3 -m unittest -v` and report the changed files, check results, and independent review verdict.

The Leader starts the workflow with the team's existing `swarmflow` tool. Use the SwarmFlow Monitor to track progress, pause, or resume. The workflow edits project files directly, so avoid concurrent edits. The default time limit is 120 minutes, set by `long_horizon.default_time_budget_minutes`. You can request a shorter budget in your message.

The workflow tracks project requirements, mandatory actions and conversation delivery separately. Checks run on a copy of the candidate. If the request requires investigation before editing, a later investigation cannot establish that order. Missing required evidence blocks acceptance. The host records launch and timing. The Leader reports back after the workflow returns. The result lists obligations that still need confirmation outside the workflow under `delivery_obligations`.

The workflow reserves time for implementation, initial checks, independent acceptance and delivery. It only extends public review when it observes eligible progress. A stage can end before the overall deadline. Use `stop_reason` to distinguish insufficient time, missing evidence and failed checks.

SwarmFlow shows `completed` when the workflow returns. Check the Long Horizon result in the Leader's report.

- `accepted` means the candidate passed public checks and independent review. If `project_state` is `changed_outside_run`, the current project has additional changes and needs to be verified again.
- `partial` means the changes have yet to pass acceptance. A run can also be blocked (`blocked`), stop early (`stopped`), or fail to restore its saved state (`resume_unsupported`). Review any changes left in the project, open questions, and records in `artifacts_dir` before deciding how to proceed.

***

## 4. Case Study

### 4.1 Case: Multi-Disciplinary Medical Expert Consultation

This case demonstrates the practical value of Swarm Skills in a medical consultation scenario.

#### Applicable Scenario

- Patient condition is complex, involving multiple systems
- Different specialist experts need to jointly evaluate
- Desire for comprehensive, structured treatment recommendations

#### User Input

```
Patient information:
- Male, 65 years old
- Chief complaint: Chest pain with difficulty breathing for 2 days
- Past medical history: Hypertension, diabetes
- Test results: ECG ST-segment elevation, elevated D-dimer

Please organize an expert consultation and provide treatment recommendations.
```

#### Team Collaboration Process

**Phase 1: Case Reception and Analysis**

```
[coordinator] Receives case information
[coordinator] Analysis: Chest pain + ECG abnormality + elevated D-dimer → involves cardiovascular and respiratory systems
[coordinator] Determines needed experts: Cardiology, Respiratory, Radiology
[coordinator] Creates consultation task #2024-001
```

**Phase 2: Expert Evaluation (Parallel)**

![Expert Evaluation](../assets/images/jiuwenswarm专家评估.png)

```
[cardiologist] Cardiovascular evaluation:
- ST-segment elevation suggests possible myocardial injury
- Recommendation: Complete cardiac enzyme panel, cardiac ultrasound
- Preliminary opinion: Rule out acute coronary syndrome

[respiratory] Respiratory system evaluation:
- Elevated D-dimer + difficulty breathing
- Recommendation: Complete pulmonary artery CTA
- Preliminary opinion: Rule out pulmonary embolism

[radiologist] Imaging analysis:
- Recommendation: Chest CT plain + enhanced scan
- Focus on pulmonary artery, coronary artery conditions
```

**Phase 3: Opinion Integration**

```
[coordinator] Collects expert opinions
[coordinator] Identifies key disagreement: Cardiogenic vs. Pulmonary origin
[coordinator] Organizes expert discussion
[Expert consensus]: Prioritize ruling out life-threatening conditions
                    Recommend simultaneous cardiac and pulmonary vascular assessment
```

**Phase 4: Output Results**

![Medical Consultation Report Overview](../assets/images/jiuwenswarm医疗就诊案例.png)

```markdown
# Consultation Report #2024-001

## Patient Information
- Male, 65 years old, chest pain with difficulty breathing for 2 days

## Expert Opinion Summary

### Cardiology Opinion
- ST-segment elevation suggests myocardial injury; need to rule out acute coronary syndrome
- Recommended tests: Cardiac enzyme panel, cardiac ultrasound, coronary CTA

### Respiratory Opinion
- Elevated D-dimer requires vigilance for pulmonary embolism
- Recommended tests: Pulmonary artery CTA, blood gas analysis

### Radiology Opinion
- Recommend chest CT enhanced scan for one-stop assessment

## Comprehensive Treatment Recommendations
1. Immediately complete cardiac enzyme panel and blood gas analysis (emergency completion)
2. Perform chest CT enhanced scan, simultaneously assessing coronary and pulmonary arteries
3. ECG monitoring, monitor vital signs
4. Determine next-step treatment plan based on test results

## Urgency Level
⚠️ High risk - Requires immediate attention

---
Consultation time: 2024-01-15 14:30
Participating experts: Cardiology Dr. Zhang, Respiratory Dr. Li, Radiology Dr. Wang
```

The screenshot below shows the actual execution result of the medical consultation Swarm Skill in JiuwenSwarm, including the completed task list and generated consultation report file:

![Medical Consultation Execution Result](../assets/images/jiuwenswarm医疗报告生成.png)

#### Swarm Skills Advantage Demonstration

| Advantage              | Ad-hoc Assembly                                              | Swarm Skill                                                                |
| ---------------------- | ------------------------------------------------------------ | ------------------------------------------------------------------------- |
| Role assignment        | Need to reassign who evaluates what every time               | Pre-defined roles (cardiology/respiratory/radiology), stable and reliable |
| Collaboration sequence | May miss steps (e.g., forgetting to integrate disagreements) | workflow\.md explicitly defines: analyze → evaluate → integrate → output  |
| Exception handling     | What if an expert times out? Ad-hoc decision                 | bind.md unified strategy: skip and note missing opinion                   |
| Output format          | Different format every time                                  | Structured, standardized report                                           |
| Reusability            | Next consultation starts from scratch again                  | Same Swarm Skill can be reused                                             |

### 4.2 Case: Research and PPT Writing Team

This case demonstrates Swarm Skills in a content production scenario.

#### Applicable Scenario

- Complete pipeline from research investigation to PPT writing
- Research and writing require different professional capabilities
- Desire for structured presentation output

#### User Input

```
Please help me complete a research report PPT on "2024 AI Industry Trends",
including market data, technology trends, and future outlook.
```

#### Team Collaboration Process

**Phase 1: Task Decomposition**

```
[coordinator] Receives research topic: "2024 AI Industry Trends"
[coordinator] Decomposes research questions: market data, technology trends, future outlook
[coordinator] Assigns research tasks to researchers
```

**Phase 2: Parallel Research**

```
[researcher-1] Researches market data: market size, growth rate, major players
[researcher-2] Researches technology trends: large models, multimodal, Agent-based
[researcher-3] Researches future outlook: regulatory trends, application prospects, challenges
```

**Phase 3: Report Writing**

```
[writer] Integrates all research findings
[writer] Writes PPT content: slide titles, key points, data chart suggestions
```

**Phase 4: Review and Revision**

```
[reviewer] Reviews report: logical coherence, data accuracy, expression clarity
[writer] Revises based on review feedback
[coordinator] Outputs final PPT content
```

***

## 5. Creation Guide

### 5.1 Creating New Swarm Skills with swarmskill-creator

JiuwenSwarm provides the `swarmskill-creator` skill to help users create, convert, or modify Swarm Skills. It includes standardized templates, decision trees, and an automated validator to ensure created Swarm Skills comply with the specification.

![swarmskill-creator](../assets/images/swarmskill-creator.png)

**Getting and Installing**:

`swarmskill-creator` is a built-in skill in JiuwenSwarm and requires no additional installation. If the skill is not available in your environment, you can obtain it through:

```bash
# Search and install from skill center
/skills search swarmskill-creator
/skills install swarmskill-creator
```

**Three modes**:

| Mode        | Use Case                                                                | Output                                                          |
| ----------- | ----------------------------------------------------------------------- | --------------------------------------------------------------- |
| **CREATE**  | Create a new team skill from scratch                                    | New `<swarmskill-name>/` directory with the complete 5-file set |
| **CONVERT** | Convert an existing single-Agent Skill to a Swarm Skill                  | Transformed `<swarmskill-name>/` directory + delta report       |
| **MODIFY**  | Modify an existing Swarm Skill (add/remove roles, adjust workflow, etc.) | Updated files                                                   |

#### Creation Workflow Example

The following demonstrates creating a "Research and Report Writing Team" as a complete creation process:

**Step 1: Determine if a Swarm Skill is needed**

First confirm: does this task truly require multi-role collaboration? A Swarm Skill is only worth creating when at least one of these applies:

1. **Adversarial blind spot**: A single Agent role-playing multiple perspectives produces converging outputs (e.g., code review, security audit)
2. **Parallel decomposition gain**: Multiple independent sub-tasks can run concurrently, and integration is non-trivial (e.g., multi-angle research)
3. **Specialization pipeline with hard handoffs**: Sequential stages with quality gates where blurring boundaries causes regressions (e.g., marketing copy: brief → draft → edit → audit)

If none apply → recommend using a single-Agent Skill instead.

**Step 2: Select collaboration pattern**

Choose a collaboration pattern based on task characteristics:

| Pattern                      | Use Case                      | Role Count | Inter-role Visibility                |
| ---------------------------- | ----------------------------- | ---------- | ------------------------------------ |
| A. Adversarial / Cross-check | Blind spot problems           | 2-4        | Not visible (isolation is the value) |
| B. Parallel decomposition    | Independent sub-tasks         | 2-N        | Not visible until integration        |
| C. Specialization pipeline   | Sequential expert stages      | 3-5        | Each stage sees prior stage output   |
| Mixed                        | Multiple justifications stack | 4-6        | Pattern-by-stage                     |

The Research and Report Writing Team fits **C. Specialization pipeline** pattern (research → writing → review, sequential stages with quality gates).

**Step 3: Design roles**

Write `roles/<id>.md` files for each role, containing 5 mandatory sections:

```
research-report-team/
├── roles/
│   ├── coordinator.md    # Coordinator: decompose tasks, integrate results
│   ├── researcher.md     # Researcher: independent research, submit findings
│   ├── writer.md         # Writer: integrate research, write report
│   └── reviewer.md       # Reviewer: review report, suggest modifications
```

**Anti-overlap test**: Write each role's 1-line motto, then ask "could one role's deliverable substitute for another's?" If yes, boundaries are blurred — redesign before proceeding.

**Step 4: Write collaboration workflow**

Write `workflow.md` with mermaid flowchart, detailed steps, and acceptance criteria:

````markdown
## Overview

```mermaid
graph TD
    L[Leader] --> C[coordinator decomposes task]
    C --> R1[researcher-1 researches]
    C --> R2[researcher-2 researches]
    R1 --> W[writer writes report]
    R2 --> W
    W --> RV[reviewer reviews]
    RV -->|Pass| OUT[Output final report]
    RV -->|Needs revision| W
```
````

**Step 5: Write boundary and exception handling**

Write `bind.md` defining resource constraints, behavioral constraints, and failure handling:

```markdown
## Resource Constraints

| Constraint | Value |
|------------|-------|
| max_parallel_teammates | 3 |
| total_wall_clock_budget | 45 minutes |
| total_token_budget | 80000 |

## Behavioral Constraints

- Leader does not write content directly; only responsible for scheduling
- Researchers cannot see each other's research process (ensures independence)
- Writer must integrate all research findings without omission
- Maximum 2 review rounds

## Failure Handling

### Insufficient Research Information
- Strategy: Request additional research directions from user
- Timeout: Provide conservative conclusions based on available research

### Review Opinion Disagreement
- Strategy: Coordinator arbitrates, choosing the more reasonable revision direction
```

**Step 6: Write dependency declarations and entry file**

Write `dependencies.yaml` and `SKILL.md`, referencing content produced in previous steps.

**Step 7: Validate**

Run the automated validator to ensure the Swarm Skill complies with the specification:

```bash
# Method 1: Use TUI built-in command (recommended, note: use absolute path in TUI, ~ is not expanded)
# Replace <skill_path> with the absolute path to your TeamSkill directory
# Example: Validate the built-in swarmskill-creator
/teamskills validate /root/.jiuwenswarm/agent/workspace/skills/swarmskill-creator --type teamskills
# For custom skills: /teamskills validate /root/.jiuwenswarm/agent/workspace/skills/<your-skill-dir> --type teamskills

# Method 2: Use standalone validation script
# Example: Validate swarmskill-creator
python3 /root/.jiuwenswarm/agent/workspace/skills/swarmskill-creator/scripts/validate_swarmskill.py /root/.jiuwenswarm/agent/workspace/skills/swarmskill-creator
```

> **Tips**:
> 1. Replace the paths in examples with your actual TeamSkill directory path
> 2. Your TeamSkill is stored at `~/.jiuwenswarm/agent/workspace/skills/<your-skill-dir>`
> 3. Use absolute paths (e.g., `/root/.jiuwenswarm/...`) in TUI commands, as `~` is not automatically expanded
> 4. Built-in skills available: `swarmskill-creator`, `skill-creator`

The validator checks:

- All 5 files are present
- Frontmatter required fields are complete (`name`, `kind`, `roles`)
- `roles` has at least 2 entries, each with `id` and `purpose`, `id` must not repeat
- Role file names match `roles[].id`
- Each role file contains 5 mandatory sections
- workflow\.md contains a mermaid diagram
- bind.md contains 3 mandatory sections
- dependencies.yaml contains `skills` and `tools` segments
- Skills/tools declared in SKILL.md appear in dependencies.yaml

**Exit code 0 = compliant**. Non-zero exit codes print specific failing checks.

### 5.2 Modifying an Existing Swarm Skill

Use `swarmskill-creator`'s MODIFY mode to modify existing Swarm Skills:

| Change Type                            | Stages to Re-run             | Files to Update                                   |
| -------------------------------------- | ---------------------------- | ------------------------------------------------- |
| Edit role Identity / Boundary / Schema | Stage 2 (affected role only) | `roles/<id>.md`                                   |
| Add or remove a role                   | Stage 1a + 2 + 3 + 4 + 5     | All 5 files                                       |
| Change workflow steps / topology       | Stage 3                      | `workflow.md` + `bind.md` (if constraints change) |
| Change bind constraints                | Stage 4                      | `bind.md`                                         |
| Change dependencies                    | Stage 2 (auto-match) + 5     | `dependencies.yaml` + `SKILL.md` frontmatter      |

**Important**: Regardless of edit size, Stage 7 (validation) must always be executed.

### 5.3 Converting a Single-Agent Skill to a Swarm Skill

Use `swarmskill-creator`'s CONVERT mode to transform an existing single-Agent Skill into a Swarm Skill:

1. **Read the source SKILL.md** and identify natural role boundaries:
   - Find embedded multi-persona setups (e.g., "act as Persona 1 / Persona 2 / Persona 3")
   - Find sequential stages with quality gates (e.g., "first do X, then validate Y, then produce Z")
   - Find checklists that branch by category (e.g., "\[ ] security \[ ] performance \[ ] readability")
2. **Articulate the conversion value**: What is lost in single-Agent form? This becomes the Swarm Skill's "why"
3. **Continue from Step 2** following the CREATE workflow

### 5.4 Publishing to Swarm Skills Hub

After creation, you can share your Swarm Skill with the community to build the team skill ecosystem together. You can publish from the WorkSwarm desktop app (recommended), from the Hub website, or from the TUI command line.

**Step 1: Validate completeness**

```bash
# Method 1: Use TUI built-in command (recommended, use absolute path in TUI)
# Example: Validate swarmskill-creator
/teamskills validate /root/.jiuwenswarm/agent/workspace/skills/swarmskill-creator --type teamskills

# Method 2: Use standalone validation script
python3 /root/.jiuwenswarm/agent/workspace/skills/swarmskill-creator/scripts/validate_swarmskill.py /root/.jiuwenswarm/agent/workspace/skills/swarmskill-creator
```

> **Note**: Replace the paths with your actual TeamSkill directory path. Your skills are stored at `~/.jiuwenswarm/agent/workspace/skills/<your-skill-dir>`.

Ensure exit code is 0 (compliant).

**Step 2: Publish from WorkSwarm**

1. Make sure the skill appears in **Skills** → **My Skills**. To add a skill from your computer, click **Create** → **Upload Skill** and select a `.zip` file that contains `SKILL.md`.
2. Click the skill to open its detail page, then click **Publish**. The **Publish resource** panel opens and shows the target Hub under **Publish to**.
3. Sign in to the Hub with **Sign in with GitHub** or **Sign in with GitCode** and complete the authorization in your browser. The Hub uses your GitHub or GitCode account as your publisher identity; you do not need a separate Hub account or API token.
4. Fill in the publishing form:

   | Field | Description |
   | ----- | ----------- |
   | **Package name** | The package identifier in the Hub. Use lowercase letters, numbers, underscores, or hyphens; maximum 64 characters |
   | **Version** | For example `1.0.0`, or a seven-character lowercase revision such as `abcdef0` |
   | **Display name** | The name shown on Hub cards and detail pages; maximum 128 characters |
   | **Description** | Shown on Hub cards and detail pages. Pre-filled from `SKILL.md` after you sign in |
   | **Tags** | Used for Hub categories, search, and discovery. Separate multiple tags with commas |
   | **Visibility** | **Public**: "Visible in Hub after moderation approval." **Private**: "Visible only to the publishing account." |
   | **Release notes** | Notes for this version |
   | **Advanced settings** | **Target Hub ID (leave empty for a new resource)** updates an existing Hub resource. **Overwrite an existing version (explicit opt-in)** replaces a version that was already submitted |

5. Click **Check package**. WorkSwarm builds a publishing snapshot and lists it under **Package review**: **Files**, **Excluded**, **Snapshot adjustments**, **Dependencies**, **Warnings**, **Fix before publishing**, and **Technical details**.
   - The snapshot contains a generated `plugin.yaml`, and the `SKILL.md` frontmatter in the snapshot is updated to match the form (for example `display_name` or `version`). These changes are listed under **Snapshot adjustments**. Your local skill folder is not modified.
   - Resolve everything under **Fix before publishing** before you continue.
   - The review is valid for a limited time (see **Review expires** under **Technical details**). If it expires, click **Check package** again.
6. Click **Confirm publish**. When the submission succeeds, the panel shows **Submitted, pending moderation** and the **Hub asset ID**, and the skill card in **My Skills** shows **Pending review**.
   - If SkillHub rejects an upload, check the reason in the publishing panel or local history. Both use the current interface language. Check the package, version or visibility as indicated.
   - If the detailed description is too long, shorten the body of `SKILL.md` to fit the displayed UTF-8 byte limit, then check the package and publish again. The limit excludes YAML frontmatter. Editing the description in the form alone will not resolve the error.
7. Track moderation on the Hub website: sign in with the same GitHub or GitCode account and open **My uploads**. A submission moves through **In screening** and **Under review** to **Published**, or ends as **Publish failed** with the reason. **Local publishing history** in the WorkSwarm panel only shows tasks started on this device; remote moderation is not polled.

> **Visibility note**: Public and Private submissions are both reviewed. After approval, a Public resource appears in the Hub marketplace, while a Private resource stays unlisted and is shown to the publisher under **My uploads**. A Hub resource is either public or private, so publish later versions of the same resource with the same **Visibility**.

**Other ways to publish**

- **Hub website**: sign in to [Swarm Skills Hub](https://swarmskills.openjiuwen.com) with GitHub or GitCode and upload a folder that contains `SKILL.md` from the Hub's publish page. See the Hub guide [发布 SwarmSkill](https://github.com/openJiuwen-ai/skillhub/blob/develop/docs/zh/4.%20%E7%94%A8%E6%88%B7%E6%8C%87%E5%8D%97/%E5%8F%91%E5%B8%83SwarmSkill.md) (Chinese).
- **TUI command line** (CLI path):

  ```
  # Publish to Swarm Skills Hub (requires authentication)
  /teamskills publish path/to/<swarmskill-name> --version 1.0.0 --token <TOKEN>

  # To overwrite an existing version, add --force
  /teamskills publish path/to/<swarmskill-name> --version 1.0.1 --token <TOKEN> --force
  ```

  > **Authentication note**: Publish and delete operations require `--token` (user Token) or `--system-token` (system Token), and you must choose exactly one. You can pre-configure your token via `/teamskills config --token <TOKEN>` to avoid entering it manually each time.

**Step 3: Maintain and update**

After publishing, you can continuously iterate:

- Re-validate after modifying roles, workflows, or constraints
- Re-publish after updating the version number
- Optimize collaboration workflows based on community feedback

### 5.5 Best Practices

| Practice                                   | Description                                                                                         |
| ------------------------------------------ | --------------------------------------------------------------------------------------------------- |
| Appropriate role granularity               | Roles should not be too fine (increases coordination cost) or too coarse (loses division advantage) |
| Clear and concise workflow                 | Avoid overly complex collaboration workflows; maintain understandability                            |
| Explicit boundary conditions               | Cover common exception scenarios in bind.md                                                         |
| Provide examples                           | Include usage examples in examples/ to reduce learning cost                                         |
| Adversarial mottos                         | Each role's motto should reflect a unique perspective, preventing role convergence                  |
| Validation is mandatory                    | Run the validator after every creation or modification                                              |
| Description follows conciseness principles | SKILL.md description ≤4 lines, recommended ≤500 characters, hard limit 1024, using WHAT / WHEN / NOT structure |

***

## Appendix

### Quick Reference

| Operation                       | Command/Method                                                     |
| ------------------------------- | ------------------------------------------------------------------ |
| Search Swarm Skills             | `/teamskills search <keyword>`                                    |
| View Swarm Skill details        | `/teamskills info <asset_id> --version <x.y.z>`                   |
| Install a Swarm Skill           | `/teamskills install <asset_id> --version <x.y.z>`                |
| List installed skills           | `/teamskills list`                                                |
| Uninstall a Swarm Skill         | `/teamskills uninstall <name>`                                    |
| Create Swarm Skill scaffold     | `/teamskills init <name> --type teamskills`                      |
| Validate Swarm Skill            | `/teamskills validate <path> --type teamskills`                  |
| Pack Swarm Skill                | `/teamskills pack <path> --output <dir>`                          |
| Configure Hub URL and Token     | `/teamskills config --market-url <url> --token <TOKEN>`           |
| Publish from WorkSwarm          | **Skills** → **My Skills** → skill details → **Publish**          |
| Check moderation status         | Hub website → **My uploads**                                      |
| Publish from the TUI            | `/teamskills publish <path> --version <x.y.z> --token <TOKEN>`    |
| Delete skill from Hub           | `/teamskills delete <skill_id> --version <x.y.z> --token <TOKEN>` |
| Create with swarmskill-creator  | Use `swarmskill-creator` skill's CREATE mode                       |
| Modify with swarmskill-creator  | Use `swarmskill-creator` skill's MODIFY mode                       |
| Convert with swarmskill-creator | Use `swarmskill-creator` skill's CONVERT mode                      |

### Frequently Asked Questions

**Q: What's the difference between a Swarm Skill and a regular Skill?**

A: A regular Skill is a capability extension for a single Agent ("how one Agent does things"), while a Swarm Skill encapsulates a complete multi-Agent collaboration pattern ("how a team of Agents works together"), including role assignments, collaboration workflows, and exception handling strategies.

**Q: How do I determine whether I need a Swarm Skill?**

A: A Swarm Skill is appropriate when: (1) a single Agent role-playing multiple perspectives would produce convergence bias; (2) multiple independent sub-tasks can run in parallel; (3) sequential stages have quality gates requiring specialized handling. If none apply, a single-Agent Skill is recommended.

**Q: Can I modify an installed Swarm Skill?**

A: Yes. Use `swarmskill-creator`'s MODIFY mode to edit the local copy. After modification, re-run the validator to confirm compliance.

**Q: Are all 5 files in the Swarm Skill structure mandatory?**

A: Yes. SKILL.md, roles/, workflow\.md, bind.md, and dependencies.yaml are all required files. The validator checks that all 5 files are present. Extension directories like `examples/`, `templates/`, and `assets/` are optional.

**Q: What is the default Swarm Skills Hub URL?**

A: The default URL is `https://swarmskills.openjiuwen.com`, which can be overridden via the `TEAM_SKILLS_HUB_BASE_URL` environment variable.

**Q: Do I need a Hub API token to publish?**

A: No. When you publish from WorkSwarm or the Hub website, you sign in with GitHub or GitCode. A token is only used by the TUI `/teamskills publish` command; see [5.4 Publishing to Swarm Skills Hub](#54-publishing-to-swarm-skills-hub).

**Q: Where can I check whether my Swarm Skill has been approved?**

A: On the Hub website under **My uploads**, signed in with the account you published with. **Local publishing history** in WorkSwarm shows the result known to the backend; remote moderation is not polled.

***

*Document version: v2.0*
*Target audience: JiuwenSwarm users, skill developers*
*Last updated: 2026-10-07*
