# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Ported from the LH research branch (pact_core/prompts.py, c7a6938); the English text is unchanged
# and a ``cn`` counterpart follows the run language.

"""Canonical PACT role prompt fragments used by the Long Horizon workers."""

from __future__ import annotations


def build_runtime_handoff_instructions(language: str = "en") -> str:
    """Runtime-only reconciliation and optional, non-authoritative observations."""
    if language == "cn":
        return _HANDOFF_CN
    return """Inspect the actual current checkout and its public check evidence before
choosing the remaining work. Separate implemented-and-verified requirements,
implemented-but-unverified requirements, and absent or failing behavior. Preserve
useful baseline behavior; a prior summary is not proof of completion.
When user-written tests are missing, derive checks from the original requirements,
public defaults, boundaries and error behavior. Record what was checked and the
observed result; missing tests do not authorize weaker requirements or a fake pass.
Follow recorded user answers that apply to the current requirements. Document
minor assumptions with their basis without turning them into hard acceptance
criteria. For material ambiguity affecting public behavior or compatibility,
record the focused user question and continue independent work; do not claim
the unresolved requirement is satisfied.
Use material=false for minor implementation choices whose evidence supports no
change to required public behavior or compatibility. Use material=true for
unresolved material ambiguity. Do not downgrade or erase an existing unresolved
question; rewording it or changing a model-reported flag is not a User answer.

An optional <pact-handoff> JSON object </pact-handoff> block can preserve observations
and questions. Use existing acceptance criterion IDs; omit sections with no entries:
{"observations":[{"requirement_id":"existing AC id", "implementation":"present",
   "checks":["task_command"], "inspection":"specific files and observed behavior"}],
 "assumptions":[{"requirement_ids":["existing AC id"],
   "assumption":"focused question or interpretation", "basis":"evidence or convention",
   "material":true}]}
implementation is present, absent or unknown. checks refer to actual public check
names; observations cannot assert a programmatic pass. The controller binds them
to its evidence, so you do not need to report checkpoint hashes or revisions.
Missing or malformed optional blocks are diagnostic only.

When the candidate is ready for review, optionally add PACT_REVIEW_READY on its own
line. Omission is valid. This is a scheduling hint; passing public tests or a ready
claim does not establish acceptance or authorize delivery."""


_HANDOFF_CN = """先检查当前实际的代码目录及其公开检查证据，再决定剩余工作。区分：已实现且已验证的需求、
已实现但未验证的需求、以及缺失或失败的行为。保留有用的基线行为；之前的总结不能证明已完成。
缺少用户编写的测试时，从原始需求、公开默认值、边界和错误行为推导检查。记录检查了什么以及观察结果；
缺少测试不意味着可以降低要求或伪造通过。
遵循适用于当前需求的已记录用户回答。记录次要假设及其依据，但不要把它们变成硬性验收标准。
对于影响公开行为或兼容性的实质性歧义，记录一个聚焦的用户问题并继续推进可独立完成的工作；
不要声称未解决的需求已经满足。
对证据表明不改变必需公开行为或兼容性的次要实现选择，使用 material=false。对未解决的实质性歧义
使用 material=true。不要降级或抹掉已有的未解决问题；改写措辞或改动模型给出的标记都不等于用户回答。

可选的 <pact-handoff> JSON 对象 </pact-handoff> 块可以保存观察和问题。使用已有的验收标准 ID；
没有条目的部分省略：
{"observations":[{"requirement_id":"existing AC id", "implementation":"present",
   "checks":["task_command"], "inspection":"specific files and observed behavior"}],
 "assumptions":[{"requirement_ids":["existing AC id"],
   "assumption":"focused question or interpretation", "basis":"evidence or convention",
   "material":true}]}
implementation 取 present、absent 或 unknown。checks 指实际的公开检查名称；observations 不能声称程序化
检查已通过。控制器会把它们绑定到自己的证据，因此不需要报告 checkpoint 哈希或修订号。
缺失或格式错误的可选块只作为诊断信息。

候选可以评审时，可以单独一行写 PACT_REVIEW_READY，不写也可以。这只是调度提示；公开测试通过或声称
就绪都不构成验收，也不授权交付。"""


__all__ = ["build_runtime_handoff_instructions"]
