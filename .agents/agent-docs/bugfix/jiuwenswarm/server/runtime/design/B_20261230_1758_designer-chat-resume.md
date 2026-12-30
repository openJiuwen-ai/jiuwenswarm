---
id: B_20261230_1758_designer-chat-resume
title: Designer chat loses progress after an interrupted run
type: B
author: BarakeelFanseuKamhoua
author_email: padacobarak@gmail.com
modules:
  - jiuwenswarm/server/runtime/design
  - jiuwenswarm/agents/harness/design/rails
files:
  - jiuwenswarm/server/runtime/design/context.py
  - jiuwenswarm/server/runtime/design/graph_compiler.py
  - jiuwenswarm/agents/harness/design/rails/designer_execution_rail.py
  - tests/unit_tests/design/test_chat_resume.py
designs: []
design_note: Restores the existing graph inspection and no-argument execution contracts.
---

# Designer chat loses progress after an interrupted run

GitCode #9324 and GitHub #17891 track this regression. After video generation failed, a fresh chat snapshot showed zero of the thirteen products saved in the linked run. The coordinator still reused them when called without arguments. Large graphs also caused the tool result to be offloaded, leaving the leader searching for a file.

The bridge writes each product to the run immediately. The coordinator copies references onto the graph after a successful trigger. The leader has no run ID of its own. Read the run linked to the current graph, expose each node's latest reference and status in a read-only snapshot, and provide stage counts directly to the leader. Count reuse using the same uploaded assets and frozen text as compilation. Explicit node and cascade execution retain their existing semantics.

The regression tests compare the chat view with compiled calls at each checkpoint and verify that an unlinked graph cannot inherit another run. The saved-project probe on both branches used real tool submission, disk reload, and local media. Before the fix, the ten-character case showed zero of thirteen references. After the fix, it showed all thirteen and dispatched only two clips and composition.
