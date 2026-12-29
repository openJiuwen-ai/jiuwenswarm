# Code review subagent

Requires the SubagentOutput API in both JiuwenSwarm and agent-core. Import the ZIP as a system plugin in the Web UI and enable it. The manifest must be at the ZIP root.

The dispose handler looks for `plan_agent` in `output.subagents`. On a match, it calls `output.subagents.remove(spec)` and exits the loop. If the preset is absent, the list stays unchanged. The register handler adds review_agent using a SubAgentSpec with a local skill, rail and tool. The host resolves their paths relative to this package.

In a Work or Code chat, ask the agent to use subagent_spawn with subagent_type review_agent to review the following code. Have the child read review_checklist and call number_review_lines. Verify the tool result and the two ReviewRail log entries.

```python
def first(items):
    return items[0]
```
