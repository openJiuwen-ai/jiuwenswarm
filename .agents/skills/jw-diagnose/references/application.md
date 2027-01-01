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

For related historical evidence search by event or function in `.agents/agent-docs/{specs,bugfix,feature-impl}`. Use the same input, deployed code and observable outcome for verification. Do not create a project asset during investigation.

## Reading the execution evidence

Use `session --session-id SID --format json --lang en` or the same selection in a saved collection. Inspect `execution.turns` for the most recent 100 request and context-owner groups. Follow the history references to the last recorded usage, category token counts, observed ordering when supplied, compaction boundaries, calls and outcomes. Compare windows only within one request and owner. A token decrease cannot prove which information survived. Missing request IDs prevent reliable attribution. A repeated tool ID with more than one outstanding call in a scope remains ambiguous.

Inspect `execution.model_calls` for the newest 100 recorded inference inputs. The reader handles inline GenAI arrays and verifies each addressed sequence before counting messages, roles, system blocks, tool definitions and responses. It limits each decoded payload to 1 MiB, the session to 16 MiB and 4,096 sequence lookups. A missing count is unknown. The first 32 matches per call require a unique earlier history result in the same session and request, a compatible execution subject and the same tool call ID. Only comparable strings get a `same_text` flag. Redaction, truncation and serialization can change a recorded response. A trace records the client-side input and cannot establish provider receipt, model attention or tool execution. No message bodies or comparison fingerprints are exported.

The helper verifies the exact session digest, schema, session ID and producer checksum before showing the Skill snapshot. It projects budget, entry counts, stale index state and omitted branches. Check the same turn's actual tool calls and context parts before asserting a Skill was loaded. Candidate descriptions and raw model inputs are excluded. Team data is a point-in-time snapshot across the session even with a request filter. Inspect unresolved dependencies, unread direct messages and broadcasts newer than an observed member cursor separately. Missing cursors and truncated tables cannot establish consumption.

### Team delivery and wakeup

Read `execution.team_handoffs` beside the team snapshot. The helper links default Core Team log records to session history or the scoped Team tables by message or task UUID. A matching session trace can anchor a wake signal without a UUID. A member name or nearby timestamp is insufficient. Request-level links need an unambiguous request. Direct read flags and explicit per-recipient broadcast `handled` receipts describe the snapshot. Missing broadcast feedback stays unknown. The high-water mark is separate.

Follow message publication, interrupt deferral, attempted delivery and read evidence independently. A failed publish can leave a durable message. A board completion can notify the Leader without any mailbox row. Autonomous dispatch can nudge an idle agent. Scheduled dispatch observes the event without that nudge and may inject a task digest directly. A subtask need not get its own digest. Verify later execution independently. Check the effective Worker Core log path, formatter and level before interpreting silence. The default deployment may suppress Team DEBUG and INFO records even when a log file exists.

## Local precedents

Add `--related` to `session`, `analyze` or `report` for local bugfix and spec candidates. The lookup uses supported observation codes and compound terms in the repository's current indexes. It returns existing paths, matching codes and original evidence references without copying document bodies. Read the relevant records and verify the same preconditions and running code. A match cannot establish recurrence. Replay uses the current checkout for this optional lookup.

## Correlating a failing test

Pass `--test-report PATH` to `session`, `analyze` or `report`. Accepted inputs are UTF-8 pytest JUnit XML with per-test `session_id` and/or `request_id` properties, and Web E2E JSON with `context` and `cases`. The helper reads a single file up to 4 MiB and 5,000 cases. Use the one-based case number to inspect an assertion locally. Results show the first 50 failures. Only explicit IDs link a case to the selected events. A session match alone cannot identify the failing turn. A backend final response does not establish browser delivery. No assertions, test names, screenshots, file locations or message bodies are copied from the report.
