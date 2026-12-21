---
name: long-horizon-coding
description: |
  Long-horizon autonomous coding on the current Team Code project: a native SwarmFlow workflow drafts an implementation, clarifies the requirement against the frozen starting state, plans, derives public checks, then alternates implementation and independent review until the change is accepted or the time budget ends.
  Use for long-running coding tasks, or when the user explicitly selects this skill for a coding task of any size.
  Skip routine quick edits unless explicitly requested. Do not use it for questions, reviews of existing code, non-code work, or a session without a project directory.
description_cn: 用于当前 Team Code 项目的长程编码，用户显式指定本技能时也可用于小型编码任务。以原生 SwarmFlow 完成以下阶段：初稿、澄清、计划、公开检查，再实现与独立复审交替，直到验收或时间用尽。
version: "0.1"
kind: swarm-skill
---

# Long Horizon Coding

A built-in SwarmFlow workflow that runs one coding task on the current Team Code project end to end. The Leader only launches it and reports its result; every stage runs as native SwarmFlow workers inside the workflow.

## Workflow

1. **Check the preconditions.**
   - The session is a Team Code session bound to a project directory.
   - The `swarmflow` tool is available. If it is not, tell the user to enable SwarmFlow for the team (`enable_swarmflow`) and stop. Do not imitate this workflow by hand.
   - Pass the original request verbatim. Keep the user's reporting instructions for your final reply. SwarmFlow records the skill launch and the host applies the workflow deadline. These are not files the coding worker must create. Explicit project deliverables, including a requested report file, and required test commands remain part of the task.
   - Do not change project files before the launch: the workflow freezes the starting state (S0) first.
2. **Launch the workflow** with the `swarmflow` tool:
   - `script_path`: the absolute path of `{skill_directory}/scripts/workflow.py`, where `{skill_directory}` is the directory that contains this `SKILL.md` (for the built-in catalog: `<workswarm-builtin directory>/references/capabilities/long-horizon-coding`).
   - `args`: a JSON string. `task` carries the user's original request verbatim. Optional: `time_budget_minutes` (a positive number, only when the user gave a time budget, capped by the host at 120 minutes by default) and `notes` (short context from the conversation; the workflow treats it as unverified hints, never as requirements).

   ```json
   {"task": "<the user's original request>", "time_budget_minutes": 90, "notes": "<optional context>"}
   ```
3. **While it runs**, do not edit the project and do not dispatch team members to edit it; the workflow owns the project until it returns. Progress appears in the SwarmFlow Monitor.
4. **Pause and resume.** Pause and resume the run as any SwarmFlow run (`resume_id` with `action`). A resumed run continues from where it was interrupted: finished stages are not repeated, an interrupted coding stage keeps its partial changes and the run goes on from them, and an interrupted understanding, planning or public-check stage starts again. Pausing does not extend the original deadline. If the saved state of the run cannot be loaded, resuming returns `resume_unsupported`; the project keeps the changes made so far.
5. **Report the result.** The SwarmFlow run shows `completed` whenever the workflow returns; the Long Horizon outcome is the `status` field of the returned result:
   - `accepted`: an independent reviewer accepted the delivered changes after the public checks passed;
   - `partial`: changes are in the project but were not accepted;
   - `blocked`: the run could not start or needs a user decision;
   - `stopped`: an error or the token budget ended the run early (nothing was rolled back);
   - `resume_unsupported`: a resumed run could not load its saved state (see step 4).

   Wait for the actual workflow result. The Deliver phase and progress messages are not final results. Report the returned status first in your final reply to the original conversation. Include the run ID and any failed or unavailable checks. Do not silently substitute a later manual check for the workflow verdict. Acknowledge any missing evidence. Answer the user's reporting requests in the conversation.
   Check the requested `delivery_obligations` against what was actually launched and returned. They are pending in the workflow result because the host finishes recording the run and you send the reply afterward. Never treat the configured time limit as proof of elapsed time. State any unverified obligations explicitly.
   Summarize `summary`, `changed_files`, `public_checks`, `acceptance`, `open_questions` and `assumptions` for the user in their language, and mention `artifacts_dir` for the detailed records. When `project_state` is `changed_outside_run`, say that the project was changed outside the run and no longer equals the reported candidate.

## Files

| File | What it contains | When to read |
|---|---|---|
| [scripts/workflow.py](scripts/workflow.py) | The SwarmFlow orchestration; the stages live in the built-in `jiuwenswarm.long_horizon` package | Only to pass its path to `swarmflow`; do not copy or edit it (an edited copy is not trusted by the host) |
