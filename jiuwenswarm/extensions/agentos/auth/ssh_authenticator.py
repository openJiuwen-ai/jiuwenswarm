# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""兼容别名：已归 ``gateway.extensions.auth(ssh_authenticator)``。"""

from agent_gateway.extensions.auth.ssh_authenticator import (
    SshPublicKeyAuthenticator,
)

__all__ = [
    "SshPublicKeyAuthenticator",
]
