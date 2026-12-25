# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
import os


def gateway_owner():
    return os.environ.get("JIUWEN_ORG_GATEWAY_NODE", "").strip()
