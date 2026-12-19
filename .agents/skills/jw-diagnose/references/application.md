# Application behavior and session evidence

Start with the failed assertion, expected user-visible result, actual effect and the relevant request. Use `session --session-id SID --format json` and narrow with `--request-id` or a time window. If there is no session, follow startup, route or test setup evidence first. A missing event in a tail or partial capture proves little.

## Find authoritative records

Paths below are relative to the selected local data root.

| Evidence | Interpretation |
|---|---|
| `profile/agent/sessions/SID/metadata.json` | Mode, work mode, team name, dispatch mode and model selection. Check archived siblings in sessions_archived. |
| `history.jsonl` | Sequence of user, tool, Team and final events. Match request, subagent, tool call and round. Check subagents and legacy history separately when relevant. |
| `profile/runtime_state/SID.yaml` | Current model and language. A later state may differ from the incident. |
| `profile/runtime_state/SID.*.skill-retrieval.json` | Skill budget evidence. File presence alone does not show model visibility. |
| `profile/.agent_teams/team.db` | Roster and per-session tasks, dependencies, messages and read cursors. Verify the schema in the installed Core's agent_teams/tools/models.py. |
| `profile/.agent_teams/TEAM/sessions/SID/tasks/` | Actual task body and revisions. Match ID and revision before checking contents. |
| `profile/.agent_teams/TEAM/team-workspace/` | Materialized prompts, tool definitions and artifacts. Materialization alone does not establish that a prompt was injected. |
| Session spans and context usage | Provider timing, execution subjects, token pressure, retries, pre/post compaction and observed context size. |

The helper projects identifiers and measurements. It intentionally omits content. If needed inspect a minimal local fragment at the referenced location and paraphrase only the facts relevant to the issue.

## Narrow the first deviation

- **Agent / model.** Check the actual mode, selected provider and attempt, request timing, first response, terminal reason, retries, control messages and cancellation. Compare the context assembled by the Harness and Rails with the output the model could actually consume. Confirm the running dependency revision before tracing into Core.
- **Tool.** Follow registration, model visibility, call, validation, permission, actual side effect, raw return, rendered_result, subsequent model input and UI state. Match by call ID. Verify large result references and truncation. Do not rerun a mutating tool for evidence.
- **Skill.** Distinguish discovery, retrieval rank, selection budget, loading, instructions in model context and execution. Reconcile directory and retrieval snapshot with the actual turn. A selection does not guarantee invocation.
- **Team.** Match dispatch mode, roster, task dependencies, assignee, transition and completion. Follow message creation, direct is_read or broadcast high-water mark, wakeup, consumption and Leader convergence. A read cursor alone cannot prove the Leader acted on the result. Current task rows are snapshots, not a full transition history.
- **Memory and context.** Compare input tokens against available context, compaction boundaries, retrieved memory and actual injection. Distinguish a cumulative counter from a per-request value. Check the original producer and history normalization for missing content.
- **File or UI.** Check actual file existence and ownership independently of a tool's success. Compare `session_state_event`, `session_snapshot`, `metadata_response`, Web processing-state decisions and `history.replaced`. Inspect pending approvals, questions and other active dispatches before expecting idle.
- **Test harness.** Check timestamps, fixtures, assertions, retries, timing and cleanup. The root pytest configuration can use a temporary home removed at teardown. Preserve authorized evidence while it exists. For Web E2E inspect report.json, backend.log, ui.log, screenshots and captured browser console. Separate a failing assertion from a product defect.

For related historical evidence search by event or function in `.agents/agent-docs/{specs,bugfix,features}`. Use the same input, deployed code and observable outcome for verification. Do not create a project asset during investigation.
