# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host layer between the native SwarmFlow runtime and the LH libraries.

Everything here hangs off existing JiuwenSwarm extension points:

* :mod:`.controller` subclasses the session's ``BackgroundTaskController`` to
  bind a trusted run's context when SwarmFlow registers the run handle;
* :mod:`.scope` and :mod:`.scope_rail` scope one worker call to one LH stage
  through the rail provider registry;
* :mod:`.worker` implements the LH worker transport on SwarmFlow primitives;
* :mod:`.workspace` and :mod:`.checks` manage S0, candidates, scratch copies
  and host-executed checks.

No module here changes agent-core behaviour.
"""
