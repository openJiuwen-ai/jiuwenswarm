# Agent Team user guide

## Introduction

Agent Team is a core collaboration feature of the JiuwenSwarm platform. It lets multiple agents form a team around one goal and complete complex work together. Unlike boosting a single agent’s capability, Agent Team emphasizes teamwork, division of labor, and continuous delivery.

When a team member uses the messaging tool to send to human members, the main conversation displays a copy for each human recipient and labels the recipient. Direct messages appear only for the addressed human. Multicasts to both humans and AI members create display copies for the human recipients only. Broadcasts create a copy for each human recipient. A message addressed to two humans therefore appears twice, with a distinct recipient label on each copy.

The enterprise edition can turn file paths under `team-workspace/artifacts/` in message text into file cards. The personal edition keeps these paths as text without generating additional cards. Existing personal-edition file cards sent through ordinary file messages remain available.

---

## Concepts

### 1.1 Positioning of Agent Team

**Agent Team is not “a stronger single agent”—it is multi-agent teamwork.**

Imagine you need to finish a complex task—for example, “deep-dive an industry and produce an analysis report.” That work spans multiple phases:

- research and information gathering  
- data analysis and structuring  
- writing and layout  
- review and polish  

If you rely on one agent, it must master research, analysis, writing, and proofreading at once, and run steps strictly one after another, which is inefficient.

Agent Team’s idea is: **let specialized agents form a team; each handles what it does best, and they complete the job together.**

> **Analogy**: Like a project team—a lead coordinates, researchers gather facts, analysts process data, and writers produce the report. Everyone focuses on their role; the team delivers the outcome.

### 1.2 Why use Agent Team?

**Limits of a single agent:**

1. **Hard to cover many phases well** — one agent rarely excels at research, analysis, execution, and proofreading all at once  
2. **Serial execution is slow** — work must proceed step by step with little parallelism  
3. **Long chains are error-prone** — omissions and drift accumulate  
4. **Hard to improve continuously** — outputs from each phase are hard for other phases to reuse and refine in time  

**Benefits of Agent Team:**

1. **Specialization** — each agent focuses on its strength; higher quality per phase  
2. **Parallelism** — multiple agents can work at once and lift throughput  
3. **Handoffs** — later steps consume earlier outputs directly  
4. **Continuous delivery** — the team pushes until the final goal is met  

### 1.3 From Harness Engineering to Coordination Engineering

Traditional agent development often focuses on **Harness Engineering** (harnessing a single agent):

- Making one agent more capable  
- Better prompts  
- Richer tools  

Agent Team shifts toward **Coordination Engineering** (orchestrating collaboration):

- How multiple agents divide work  
- Collaboration mechanics and process  
- Task flow and result aggregation  

> **Takeaway**: The core of Agent Team is not “the strongest agent,” but **better coordination**—how you organize the team, assign tasks, and move the process forward.

---

## Usage guide

### 2.1 When to use Agent Team

**When is Agent Team a good fit?**

Agent Team fits these kinds of tasks:

| Task trait | Good for Agent Team? | Notes |
|------------|----------------------|-------|
| **Long chain, many steps** | Yes | Multiple phases that can run somewhat independently |
| **Clear role split** | Yes | Different phases need different expertise |
| **Parallelizable** | Yes | Some work can run concurrently |
| **Needs iteration** | Yes | Multiple rounds of refinement |
| **Simple Q&A** | No | One agent is enough |
| **Single-step task** | No | No real need for teamwork |

**Typical scenarios:**

1. **Deep research → report**  
   - Research agent gathers information  
   - Analysis agent processes data  
   - Writing agent drafts the report  
   - Proofreading agent polishes content  

2. **Materials → proposal**  
   - Organize agent sorts materials  
   - Analysis agent extracts key points  
   - Design agent shapes the proposal  
   - Review agent refines the plan  

3. **Multi-role content production**  
   - Creative agent proposes ideas  
   - Writing agent drafts content  
   - Editing agent improves layout  
   - Review agent checks quality  

4. **Complex split execution**  
   - Planning agent breaks down work  
   - Execution agents run tasks in parallel  
   - Merge agent integrates results  
   - Validation agent checks completeness  

### 2.2 Collaboration flow

**Core collaboration path:**

```text
User states goal → Leader analyzes → Leader forms team → Leader breaks down tasks
→ Teammates claim tasks → Teammates execute → Teammates report back
→ Leader consolidates → Final deliverable
```

**Step by step:**

#### Step 1: User states the goal

The user describes the objective in natural language, for example:

- “Research the new energy vehicle industry and produce an analysis report.”  
- “Organize these technical docs into a user guide.”  

#### Step 2: Leader analyzes requirements

After receiving the goal, the Leader agent:

- Understands the core need  
- Maps phases of work  
- Estimates roles required  
- Drafts an overall execution plan  

#### Step 3: Leader forms the team

The Leader:

- Selects agent roles (e.g. research, analysis, writing)  
- Assigns work per role  
- Sets dependencies between tasks  

#### Step 4: Teammates claim tasks

Teammates:

- Claim tasks that match their strengths  
- Confirm scope, requirements, and inputs  
- Prepare resources and start execution  

#### Step 5: Teammates execute

Teammates:

- Complete work per task specification  
- Escalate to the Leader when blocked  
- Produce intermediate results or deliverables  

#### Step 6: Teammates report results

When tasks finish, teammates:

- Report outcomes to the Leader  
- Submit intermediate artifacts or deliverables  
- Wait for follow-up assignments  

#### Step 7: Leader consolidates results

The Leader:

- Integrates outputs from all teammates  
- Checks task completion  
- Produces the final deliverable  

> **Important**: This is **team collaboration**, not the user manually invoking agents one by one. You only state the goal; the team runs the workflow automatically.

**Task dependencies:**

Tasks can depend on each other:

- **Prerequisite** — must finish before dependents can run  
- **Dependent** — waits on prerequisite outputs  
- **Parallel** — no blocking dependency; can run concurrently  

Example for “research → report”:

- Research (prerequisite) → Analysis (dependent) → Writing (dependent)  
- Layout may run in parallel with parts of writing  
- Proofreading waits until drafting completes  

### 2.3 Starting Agent Team mode

Agent Team mode is a dedicated collaboration mode on JiuwenSwarm. You can start it as follows:

**Method 1: Switch from the chat UI**

On the JiuwenSwarm chat page, switch to **cluster mode** (Agent Team mode). This is the simplest path—pick the mode in the conversation UI.

![Mode switch control](../assets/images/切换到集群模式.png)

After you click **Cluster mode**, the UI switches to Agent Team mode:

![Cluster mode active](../assets/images/集群模式激活.png)

**Method 2: `/mode` in a channel**

In a channel conversation, run:

```text
/mode team
```

The current thread enters Agent Team mode, and the Leader agent coordinates tasks.

Under **Settings → Experimental → Scheduled Dispatch**, turn on **Disable Code Todo reminders** to stop adding periodic Todo reminders to Code team members' context during scheduled dispatch. Members can still use Todo tools. The switch defaults to off and is stored at `modes.team.jiuwen_team.disable_code_todo_reminder`.

**How to write prompts in Agent Team mode**

Prompting is similar to normal chat, but for smoother runs:

1. **State the goal clearly** — describe the final deliverable, e.g. “Research the new energy vehicle industry and produce an analysis report.”  
2. **Define scope** — boundaries such as “focus on the domestic market, last three years.”  
3. **Add constraints** — format, length, tone, e.g. “include charts; at least 5,000 words.”  
4. **Prefer one complete message** — put the full request in one prompt when possible to avoid repeated replanning.  

**Reopening a team conversation**

After you reopen a conversation or resume a stopped team, expand **Team** in the right sidebar to see its current members. They appear even when **Progress** shows “No tasks currently.” Members who leave reappear when they rejoin.

### 2.4 Team Skills

In Agent Team mode you can still use and develop **Skills**. Each agent can configure and use skills.

**Skills exist exactly once on disk:**

An installed skill lives only in the global skill library `~/.jiuwenswarm/agent/workspace/skills/`. Neither the team workspace nor a member workspace has a `skills/` directory, a symlink view, or a copy.

**Who may see which skill is metadata, not a directory:**

- **Member visibility** — one `skills-visibility.json` at each agent workspace root, holding that member's `allow` / `deny` lists  
- **Team visibility** — one `skills-visibility.json` at the `team-workspace/` root, applied to every member  
- **Composition** — visible = member allow ∪ team allow; denied = member deny ∪ team deny ∪ library-wide disabled. `deny` always wins over `allow`; an empty `allow` means "no filtering", i.e. inherit the whole library  

Changing visibility only rewrites those two JSON documents — no file-system work — and takes effect on the next turn.

**Three behaviours you will notice:**

1. **Everything is visible by default.** With no lists configured, `allow` is empty and the member inherits the whole library; skills you install later show up for members automatically, with nothing to distribute.
2. **The `skills` list in your config is a starting value, not the current one.** The `skills` list under each role in `agents` is written as the initial `allow` only when that member's visibility declaration is first created. Once the declaration exists, editing the config will not overwrite it — adjust visibility afterwards through the `skills.visibility.get` / `skills.visibility.set` / `skills.visibility.update` interfaces instead, so you never hit the "I changed the config and nothing happened" surprise.
3. **A team-level `deny` cannot be undone by a member.** A skill denied in the team declaration stays unavailable even if the member lists it in its own `allow`. Team `deny` is the hard constraint used to lock something down team-wide.

**How skills help the team:**

1. **Stronger expertise** — skills extend what each agent can do in its domain  
2. **One source of tooling** — the whole team reads the same library, so installing once serves everyone and no copy can drift  
3. **Higher efficiency** — skills help agents finish assigned work faster  

> For detailed usage and development of Team Skills, see [Swarm Skills](SwarmSkills.md).

### 2.5 Team Memory

Uninstalling an expert group revokes access to its team memory. Reinstalling it under the same account and project restores access for the main agent and returning experts in the current package. If the Local service is offline, the team retries when it next connects with the same installation identity. A new installation identity does not inherit access from the pending roster. Installing an already enabled group again leaves manually removed members out of the team.

**Round definition**: In Agent Team, a round is one complete team collaboration cycle, typically including task assignment, execution, reporting, and consolidation.

In Agent Team mode, each team has two-layer memory: each member's own **personal memory** (independent read/write) and a shared **`TEAM_MEMORY.md`** (read-only to all members; the Leader writes it via an extractor agent at the end of each round).

**Team lifecycle and memory behavior:**

| Lifecycle | Personal Memory | Team Memory | Applicable Scenarios |
|-----------|-----------------|-------------|----------------------|
| **Temporary team** | Read-only access to parent agent's workspace memory | None | One-off tasks, use-and-discard |
| **Persistent team** | Each member reads/writes independently | Auto-extracted + accumulated across rounds | Long-term collaboration, experience accumulation |

**Detailed explanation:**

- **Temporary team**:
  - Members have read-only access to the parent agent's workspace memory and cannot pollute the source memory
  - No team memory; nothing persists after the team is destroyed
  - Suitable for one-off tasks and use-and-discard scenarios

- **Persistent team**:
  - Each member has independent personal memory with read/write support
  - Team memory is auto-extracted by the Leader at the end of each round and accumulates across rounds
  - Predefined members' existing workspaces are continued via symlink
  - Suitable for long-term collaboration and scenarios requiring experience accumulation

**Memory hierarchy and access permissions:**

| Layer | Access Permission | Writer |
|-------|-------------------|--------|
| Personal memory | Exclusive to the member | The member itself (via memory tool calls in session) |
| Team memory | Read-only to all members | Leader writes via extractor agent at the end of each round |

For the full storage layout, extraction categories (`[decision]` / `[lesson]` / `[member]` / `[context]`), and cross-team / cross-member isolation, see [Memory → Agent Team Memory](Memory.md#advanced-agent-swarm-team-memory).

### 2.6 Pausing and resuming SwarmFlow workflows

When a session has running SwarmFlow workflows (visible in the tree view), their start/stop follows the session/team lifecycle:

- **Pause** — clicking the **Stop** button in the send area pauses background workflows too; they stay resumable, not terminated.
- **Switch / new session** — resumable workflows of that session are cleaned up (progress is kept; switching back can cold-resume them).
- **Close the browser tab** — nothing changes; the team and its workflows keep running and the live state is there when you reopen the session. TUI `/exit` / double Ctrl+C trigger a fallback pause that keeps the progress ledger.

Paused workflows do **not** auto-resume: after you send a message, the Leader decides whether (and which) to resume; you can also **pause / resume / stop** an individual run in the tree view. After a restart or switching back, unfinished workflows are restored in the tree view as “paused, pending resume”, with their buttons greyed out until the Leader resumes them.

### 2.7 Bringing installed experts into the team

Experts installed on this machine — single experts (Agent Templates) and expert groups (Agent Groups) — can join a running team. Ask in plain words, e.g. "bring in a finance expert to analyse this fund", and the Leader will:

1. browse what is installed with `view_experts` / `view_expert_groups` (a group's `get` shows its full member list);
2. register the expert as a teammate with `spawn_expert`, naming a single expert, or a group member together with its group. The teammate runs with that expert's own persona, skills and tools; the Leader can only add a note about what this instance covers on top of the expert's description and persona.

A few things to know:

- Only installed experts can be used; nothing is downloaded during a conversation.
- When the session is bound to an expert group, the Leader can spawn more instances of a group member (for example `clip-2` next to `clip`); they are identical to the member the team started with, even if the package is upgraded later.
- An expert that runs on an external CLI (Claude Code / Codex) needs that CLI enabled for teams, just like other external CLI members.
- External experts inherit the team's CLI executable path, working directory, and other deployment settings; templates add skills and behavior settings. Custom-path detection verifies the program identity, so Claude and Codex paths are not interchangeable. Recreate the team after changing its launch configuration.
- A spawned expert keeps the version it was spawned with: upgrading or uninstalling the package later does not change members already in the team.

### 2.8 Leader goal mode for scheduled teams

Enable **Leader goal mode** under **Settings → Experimental features → Scheduled dispatch**. It is off by default and applies only to scheduled dispatch and newly created teams. Bound and running teams retain their configuration snapshots.

When current tasks finish but the original goal remains unmet, the leader checks the goal and organizes further work as needed. The default policy uses `hybrid` evaluation and allows **10 automatic continuation attempts**, without a token budget. These attempts differ from model iterations and task retries. When the goal becomes blocked, the page ends the current processing state and displays the reason; additional input can resume work.

Turning off scheduled dispatch clears and disables the leader goal setting. Turning scheduled dispatch back on does not restore it. Autonomous sessions never enable the leader goal, including when YAML or an older template contains `leader.goal`. External CLI leaders do not support this setting.

![Leader goal mode in scheduled dispatch](../assets/images/team-leader-goal/en-narrow.png)

Advanced configuration belongs under `modes.team.<template>` (`jiuwen_team` by default):

```yaml
dispatch_mode: scheduled
leader:
  goal:
    strategy: hybrid
    max_attempts: 10
member_goal: null
```

With trajectory diagnosis enabled, newly captured independent Goal model assessments appear in a separate collapsible section under the leader. It shows the attempt, model verdict, tokens, duration and complete request details. Goal-driven execution rounds remain on the leader trajectory. Historical records without purpose metadata retain their original presentation.

Missing or `null` policies disable the feature; `{}` uses the default strategy and attempt limit. Strategies are `agent_report`, `transcript`, and `hybrid`. The attempt limit accepts a positive integer, or explicit `null` for unlimited attempts. The settings page exposes only the leader switch and preserves existing manual strategy and attempt values while enabled. Member policies are YAML/template only and disabled by default. Configuration rejects `token_budget` and other unknown policy fields.

### 2.9 Choosing the leader engine per conversation

The "+" menu of a team conversation has a "Leader Engine" choice that runs this conversation's leader on **Jiuwen** (native), **Claude** or **Codex**. The default is `modes.team.jiuwen_team.leader.cli_agent` from the configuration file, or Jiuwen when it is not set.

- Claude / Codex must first be enabled under Settings → Agents → Third-party agents, with their SDK installed; options that are not enabled are greyed out.
- The choice takes effect when the first message builds the team and is stored with the conversation, so a page refresh or an automatic team recovery keeps it.
- Once the team is built the choice is read-only: a running leader is never moved to another engine, because a native leader's conversation and a third-party harness thread cannot be carried across. Start a new conversation to switch.
- A third-party leader does not support leader goal mode (`leader.goal`): choosing Claude / Codex while a scheduled team has the leader goal on fails the team build until the leader goal is turned off.

---

## Case study

### Goal

Deep research on the new energy vehicle industry and deliver an analysis report.

### User input

```text
Research the new energy vehicle industry—development status, major vendors, and technology trends—and produce an analysis report.
```

### Collaboration process

**Leader analyzes requirements**

After receiving the goal, the Leader:

- Phases: industry overview, competitive landscape, technology trends, market outlook, integration and writing  
- Roles: industry analyst, competitive analyst, technology analyst, market analyst, writing lead  
- Plan: research first, then analysis, then writing  

![Leader analyzes requirements](../assets/images/leader分析需求.png)

**Leader forms the team**

The Leader assigns roles, for example:

- Industry analyst — industry overview  
- Competitive analyst — OEM competitive landscape  
- Technology analyst — technology trends  
- Market analyst — market outlook  
- Writing lead — integrate and write the report  

![Leader forms the team](../assets/images/leader组建团队.png)

**Teammate Agent executes**

After assignment, teammate agents execute their tasks.

![Teammates receive and run tasks](../assets/images/团队成员接收任务.png)

**Leader summarizes results**

The Leader merges all outputs:

- Checks completion  
- Integrates the final report  
- Delivers results to the user  

![Leader summarizes results](../assets/images/leader总结结果.png)

### Output

Final deliverable: a complete new energy vehicle industry report including:

- Industry development status  
- Major player analysis  
- Technology trend summary  
- Charts and figures as produced  

![Team outcome](../assets/images/team结果.png)

---

## Collaboration model

### 3.1 Roles

**Leader Agent responsibilities**

The Leader is the team lead. Main duties:

| Responsibility | Description |
|----------------|-------------|
| **Goal understanding** | Interpret the user’s objective and core needs |
| **Team formation** | Assemble the right agent team for the task |
| **Task planning** | Decompose work and assign teammates |
| **Key decisions** | Approve important choices and coordinate execution |
| **Overall progress** | Monitor progress and keep the team moving |
| **Consolidation** | Merge teammate outputs into the final artifact |

**Teammate Agent responsibilities**

Teammates are executors. Main duties:

| Responsibility | Description |
|----------------|-------------|
| **Claim tasks** | Take work that fits their strengths |
| **Execute independently** | Deliver per task specification |
| **Escalate** | Ask the Leader when blocked |
| **Report results** | Report completion and outcomes to the Leader |
| **Submit artifacts** | Hand off intermediates for downstream steps |

**Tiered autonomy**

Agent Team uses **tiered autonomous collaboration**:

- **Not fully manual orchestration** — users need not assign every sub-task  
- **Not unmanaged** — the Leader coordinates so execution stays orderly  
- **Autonomous claiming** — teammates can pick suitable tasks and apply their strengths  
- **Joint advancement** — Leader and teammates push the work forward together  

> **Summary**: The Leader coordinates; teammates execute; both sides complete the task together.

### 3.2 Shared collaboration

**Team shared workspace**

Agent Team provides a shared workspace where members collaborate on the same intermediate artifacts.

**Typical shared content:**

- Research outputs  
- Analysis data  
- Report drafts  
- Intermediate documents  
- Task status  

**Why sharing helps:**

1. **Continuous flow** — research, analysis, drafts, and other artifacts move through the team  
2. **Less duplication** — agents reuse prior outputs instead of redoing work  
3. **Live reference** — later steps can immediately use earlier outputs  
4. **Joint refinement** — multiple agents can improve the same document  

**Shared workspace layout**

Agent Team storage has two layers: **team shared workspace** and **per-member workspaces**.

- **Team shared workspace (`team-workspace`)** — shared by all members; holds team artifacts. Each Agent Team session gets its own folder containing `team-workspace`.  
- **Per-member workspaces (`workspaces`)** — private space per agent for config, memory, and todos.  

> Skills themselves are not in this tree: they live only in the global library `~/.jiuwenswarm/agent/workspace/skills/`. The `skills-visibility.json` documents below only declare *which* of the library's skills are visible.

Full path layout:

```text
.agent_teams/                          ← Agent Team root
└── <team_name>/                       ← one folder per team
    ├── team-workspace/                ← shared by all members
    │   ├── artifacts/                 ← team outputs
    │   │   ├── code/                  ← code artifacts
    │   │   ├── docs/                  ← document artifacts
    │   │   └── reports/               ← report artifacts
    │   └── skills-visibility.json     ← team skill visibility (not the skills)
    └── workspaces/                    ← per-member workspaces
        └── <agent_name>_workspace/    ← each agent’s private space
            ├── AGENT.md               ← agent configuration
            ├── memory/                ← personal long-term memory (general scenario)
            ├── coding_memory/         ← personal coding memory (coding scenario)
            ├── skills-visibility.json ← member skill visibility (not the skills)
            ├── todo/                  ← todos
            └── ...                    ← other agent-specific files
```

**Collaboration mechanisms:**

- **Shared directory** — one team directory holds intermediate artifacts  
- **Conflict control** — reduces clashes when multiple agents edit the same file  
- **Version management** — tracks changes to intermediates for traceability  

> **UX**: Users can view shared intermediates and follow progress without manually passing files.

### 3.3 Task progression

**Event-driven execution**

Agent Team does not stop after a one-time assignment; it advances through events:

**How progression works:**

1. **Task status changes** — completing a task can automatically unlock the next  
2. **Messaging** — agents coordinate via messages  
3. **Recovery** — the team can recover and adjust when exceptions occur  

**What users can observe:**

1. **Automatic advancement** — after prerequisites finish, downstream tasks start  
2. **Leader approval for key decisions** — important choices may require Leader sign-off  
3. **Traceable team state** — users can follow task progress, member status, and consolidated results  

**Example chain** for “research → report”:

- Research completes → analysis starts automatically  
- Analysis completes → writing starts automatically  
- Writing completes → proofreading starts automatically  
- Proofreading completes → Leader summarizes results  

> **Takeaway**: Agent Team keeps running as a team—it does not end after a single assignment. Tasks flow automatically; collaboration continues until the final goal is reached.

---

## FAQ

### Q1: Agent Team vs normal chat?

**Normal chat**: one agent interacting with the user—good for simple Q&A and single-step tasks.

**Agent Team**: multiple agents collaborating—good for complex, multi-phase work.

### Q2: How do I know if I need Agent Team?

Ask:

- Does the task need multiple phases?  
- Do different phases need different expertise?  
- Can parts run in parallel?  
- Does it need multiple refinement rounds?  

If the answers are mostly yes, Agent Team is a good fit.

### Q3: Leader vs Teammate?

**Leader Agent**: coordination—goal understanding, team formation, task planning, key decisions, overall progress, consolidation.

**Teammate Agent**: execution—claim tasks, execute independently, escalate, report results, submit artifacts.

### Q4: How does Agent Team keep tasks moving?

Agent Team uses event-driven mechanics:

- Task status changes automatically trigger follow-on tasks  
- Agents coordinate via messaging  
- Exceptions can be recovered and adjusted automatically  

### Q5: Can users see collaboration?

Yes. Users can observe:

- Task progress  
- Agent member status  
- Intermediate artifacts and consolidated results  

### Q6: Can multiple Team sessions run in the same channel at the same time?

Local runtime supports multiple concurrent Team sessions in the same channel. Switching the currently viewed session only affects the UI display and does not stop background tasks of other sessions; pause, cancel, and delete operations act on the specified session only.

Distributed runtime keeps single-active-session semantics per channel. Creating or switching to another Team session first stops the existing active or pending session in that channel, so remote member bootstrap, transport connections, and runtime resources are not reused across sessions.

**SwarmFlow background workflows** started by the Leader in a session follow the same team lifecycle: pause → the workflows pause too (resumable); switch / new session → resumable workflows are cleaned up (progress kept, resumable when switching back); close the browser tab → untouched, keeps running; TUI exit → a fallback pause keeps progress. See “2.6 Pausing and resuming SwarmFlow workflows” above for the full behavior.

---

## Appendix

### Related resources

- [openJiuwen tech blog: Agent Team](https://openjiuwen.com/blogs/blog-artical?id=225)

---

*Simplified Chinese: [Agent Team](../zh/AgentTeam.md)*
