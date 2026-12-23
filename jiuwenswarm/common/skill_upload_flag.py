# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise ``assets.import`` local skill upload flag on the REST southbound.

The Gateway writes the flag into ``X-Jiuwenswarm-Allow-Local-Skill-Upload``
(``1`` / ``0``); AgentServer rebuilds ``metadata["allow_local_skill_upload"]``.
The literal is kept in sync with agent-gateway's ``upload_guard`` instead of
being imported, so either side can ship first.
"""

from __future__ import annotations

HEADER_NAME = "X-Jiuwenswarm-Allow-Local-Skill-Upload"
METADATA_KEY = "allow_local_skill_upload"
