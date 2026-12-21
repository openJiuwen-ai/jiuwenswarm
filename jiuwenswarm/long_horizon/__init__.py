# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Long Horizon Coding: a SwarmFlow-native long-horizon coding skill.

The package keeps the Long Horizon (LH) business libraries (requirement
clarification, repository localization, experience recall and execution-time
control policies) and runs them on JiuwenSwarm's native SwarmFlow runtime:

* ``host``: the thin host layer that binds a trusted workflow run to its Team
  Code session, scopes each worker call to one LH stage, captures real tool
  evidence and manages S0 / candidate / scratch workspaces.
* ``flow``: the stage functions the built-in ``long-horizon-coding`` workflow
  script orchestrates.
* the remaining modules are LH libraries ported from the LH research branch.

Importing this package has no side effects; submodules are imported lazily by
their callers.
"""
