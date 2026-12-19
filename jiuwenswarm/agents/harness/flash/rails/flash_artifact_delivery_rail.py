# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Flash 产物检测与交付守卫 rail。

Flash 没有任务执行 rail，产物检测、回合登记与后处理 hook 走 ``ArtifactPostProcessRail``；
交付守卫的实现与 Deep 共用（``ArtifactDeliveryGuardRail``），这里只做组合：守卫排在前面，
它没有拦下的工具调用经 ``super()`` 交给产物检测。Flash 不注入 Code 署名，
也不持有 todo 或任务计划状态。
"""

from __future__ import annotations

from jiuwenswarm.agents.harness.common.rails.artifact_post_process_rail import ArtifactPostProcessRail
from jiuwenswarm.agents.harness.common.rails.deep_artifact_delivery_rail import (
    ArtifactDeliveryGuardRail,
    DeliveryState,
)


class FlashArtifactDeliveryRail(ArtifactDeliveryGuardRail, ArtifactPostProcessRail):
    """Flash 模式的产物 rail：检测与后处理同父类，署名关闭，另带交付守卫。"""

    log_prefix = "[FlashArtifactDeliveryRail]"

    def __init__(self) -> None:
        super().__init__(coauthor_header_enabled=False)


__all__ = ["DeliveryState", "FlashArtifactDeliveryRail"]
