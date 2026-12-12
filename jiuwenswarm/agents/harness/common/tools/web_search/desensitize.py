# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web 工具返回文本进模型上下文前的 PII/敏感字段脱敏。

招聘 / 企业信息等网页标题、正文常内联个人信息（手机号、邮箱、身份证号、统一社会
信用代码、法定代表人、政治面貌等），写入模型上下文后可能触发上游内容审核拦截并
中断会话，因此在格式化入口做确定性脱敏。

这里做**确定性、默认开启**的脱敏，与展示链路（``sensitive_mask`` / 日志脱敏）解耦：
- 作用于进入模型上下文的标题、正文（Content/Snippet）与 Answer，不改 URL/source
  等结构化字段；
- 不依赖 ``security_mask`` 包或配置开关；
- 脱敏后保留占位符（如 ``[手机号已脱敏]``），让模型仍知道「该字段存在但已隐藏」。

当前覆盖入口：``web_search`` / ``web_flash`` 的响应格式化（``response.py``），以及
``fetch_webpage`` 的正文抓取（``web_fetch_tools.py``）。
"""

from __future__ import annotations

import re

# 邮箱 / 手机号 / 身份证：与 LogMaskingEngine 内置规则同口径（builtin_email /
# builtin_cn_mobile / builtin_cn_id_card），保证两套脱敏对同一文本的判定一致。
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_MOBILE = re.compile(r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d{9}(?!\d)")
_ID_CARD = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
# 企业工商 / 求职表单里易被审核误判为「敏感信息」的字段。
# 关键约束：标签后必须跟显式分隔符（冒号 / 「为|是」），仅允许水平空格、禁止跨行；
# 值域用窄字集（汉字 / 字母 / 数字 / 中点），排除全角括号、顿号等标点，
# 避免把「法定代表人履职情况」这类零分隔叙述句、或换行后的下一个字段当成值吃掉。
_CREDIT_CODE = re.compile(
    r"统一社会信用代码(?:[:：]|为|是)[ \t　]*[0-9A-Z]{18}(?![0-9A-Z])"
)
_POLITICAL_STATUS = re.compile(r"政治面貌[ \t　]*[:：][ \t　]*[\u4e00-\u9fa5]{1,10}")
_LEGAL_REP = re.compile(
    r"法定代表(?:人)?[ \t　]*[:：][ \t　]*[\u4e00-\u9fa5·]{2,12}"
)

# 顺序敏感：先脱「标签锚定」的特异字段，再脱裸号码，避免裸数字正则把标签后的值
# 也吃掉，或产生跨规则的重复替换。
_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (_CREDIT_CODE, "[统一社会信用代码已脱敏]"),
    (_LEGAL_REP, "[法定代表人已脱敏]"),
    (_POLITICAL_STATUS, "[政治面貌已脱敏]"),
    (_EMAIL, "[邮箱已脱敏]"),
    (_MOBILE, "[手机号已脱敏]"),
    (_ID_CARD, "[证件号已脱敏]"),
)


def desensitize_web_search_text(text: str) -> str:
    """对 web 搜索结果正文做 PII/敏感字段脱敏；空串/非字符串原样返回。"""
    if not isinstance(text, str) or not text:
        return text
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


__all__ = ["desensitize_web_search_text"]