# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Code-mode artifact post-processing without task lifecycle ownership."""

from __future__ import annotations

from jiuwenswarm.agents.harness.common.rails.artifact_post_process_rail import (
    ArtifactPostProcessRail,
    add_officeace_coauthor_header,
)


class CodingArtifactPostProcessRail(ArtifactPostProcessRail):
    """Detect code-mode artifacts and run extension post-process hooks.

    This rail deliberately owns no todo or task-plan state. It only reuses the
    canonical artifact detection and hook helpers shared with TaskExecutionRail
    and SkillTurboArtifactRail.
    """

    log_prefix = "[CodingArtifactPostProcessRail]"


__all__ = ["CodingArtifactPostProcessRail", "add_officeace_coauthor_header"]
