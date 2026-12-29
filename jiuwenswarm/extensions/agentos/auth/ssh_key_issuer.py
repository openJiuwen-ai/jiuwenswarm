# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""兼容别名：已归 ``gateway.extensions.auth(ssh_key_issuer)``。"""

from agent_gateway.extensions.auth.ssh_key_issuer import (
    SshKeyIssuer,
    AgentOSSshKeyIssuer,
)

__all__ = [
    "SshKeyIssuer",
    "AgentOSSshKeyIssuer",
]
