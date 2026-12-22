# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Requirement clarification library ported from the Long Horizon branch.

The modules keep their original algorithms and prompts. Model calls go through
the worker transport defined in :mod:`jiuwenswarm.long_horizon.transport`;
inside a SwarmFlow run that transport is
:class:`jiuwenswarm.long_horizon.host.worker.SwarmflowWorker`.
"""
