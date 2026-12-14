# On-demand Swarm startup initialization

Personal single-Agent CLI requests do not eagerly load the Web/Team A2UI integration. Minimal also avoids initializing the full Work adapter and skill manager for unrelated first requests. Selected skills are prepared before the model request; skill_tool prepares its manager after authorization and before its admitted execution.

Permissions, history recovery, checkpoints, context compression and enabled capabilities retain their existing semantics. Web, Team and enterprise snapshots initialize when used. Parser, MCP and Symphony aggregation imports inside Core remain governed by the pinned dependency.

This optimization does not add a CLI mode. Process CLI Minimal help, interactive access and environment mapping are completed in a separate PR, and the changes can be reviewed and merged independently. Some initialization costs may move into Runner/Agent assembly; a shorter individual window does not imply an equal first-response improvement.
