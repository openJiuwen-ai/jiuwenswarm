"""User-facing strings in Chinese and English.

WebUI text props accept either a plain string or ``{"zh": ..., "en": ...}``; the
host picks the language that matches the browser. Every visible string of the
plugin goes through :func:`label` so nothing is hard-coded to one language.
"""

from __future__ import annotations

Localized = dict[str, str]


def label(zh: str, en: str) -> Localized:
    """Return one localized text value for WebUI text props."""

    return {"zh": zh, "en": en}


ENTRY = label("反馈", "Feedback")
TITLE = label("反馈", "Feedback")

CHOICE_INTRO = label("请选择要反馈的内容", "What would you like to tell us?")
FEATURE_NAME = label("新功能需求", "Feature request")
FEATURE_DESC = label("告诉我们你希望新增什么功能", "Suggest a feature you would like to see")
BUG_NAME = label("问题反馈", "Report a problem")
BUG_DESC = label("反馈使用过程中遇到的问题", "Report something that went wrong")

FORM_FEATURE_TITLE = label("新功能需求", "Feature request")
FORM_BUG_TITLE = label("问题反馈", "Report a problem")
# Shown under the reply, or under the error line, of a failed turn; no dialog
# is opened without the user asking.
TURN_FAILED_NOTE = label("这一轮执行出错了", "This run failed")
REPORT_ENTRY = label("提交反馈", "Submit feedback")
REPORTED = label("已反馈", "Reported")
FEATURE_TITLE_LABEL = label("功能名称", "Feature name")
FEATURE_TITLE_REQUIRED = label("请填写功能名称", "Please enter the feature name")
FEATURE_CONTENT_LABEL = label("功能需求内容", "What should it do")
FEATURE_CONTENT_PLACEHOLDER = label(
    "描述你期望的功能：使用场景、期望的行为……", "Describe what you expect: when you would use it, what it should do…"
)
BUG_CONTENT_LABEL = label("问题描述", "Description")
BUG_CONTENT_PLACEHOLDER = label(
    "描述你做了什么、期望什么、实际发生了什么", "Describe what you did, what you expected, and what actually happened"
)
CONTENT_REQUIRED = label("请填写至少 10 个字的内容", "Please enter at least 10 characters")
CONTENT_TOO_LONG = label("内容过长，请精简到 2000 字以内", "The text is too long; please keep it under 2000 characters")
ATTACH_LOGS_LABEL = label("上传应用运行日志", "Upload application logs")
ATTACH_LOGS_NOTE = label(
    "不含对话内容，仅上传到反馈云服务用于问题排查。",
    "Contains no conversation content and is uploaded only to the feedback service for troubleshooting.",
)
CONTACT_LABEL = label("联系方式", "Contact")
CONTACT_NOTE = label("选填。仅用于跟进这条反馈。", "Optional. Used only to follow up on this feedback.")
CONTACT_INVALID = label("请填写有效的邮箱地址", "Please enter a valid email address")

BACK = label("返回", "Back")
CANCEL = label("取消", "Cancel")
SUBMIT = label("提交", "Submit")
CLOSE = label("关闭", "Close")
SUCCESS_TITLE = label("感谢您的反馈，已收到", "Thanks for your feedback")
SUCCESS_NOTE = label("维护者会查看这条反馈。", "A maintainer will review it.")

# Error codes produced by the plugin and by the cloud service.
ERROR_TEXTS: dict[str, Localized] = {
    "not_configured": label(
        "反馈服务尚未配置，暂时无法提交。", "The feedback service is not configured yet; nothing was sent."
    ),
    "insecure_address": label(
        "反馈服务地址不是 https，为保护你的数据没有发送。请把地址改为 https 后重试。",
        "The feedback service address is not https; nothing was sent, to protect your data. "
        "Change the address to https and retry.",
    ),
    "service_unavailable": label("反馈服务暂时不可用，请稍后重试。", "The feedback service is unavailable. Please retry later."),
    "network": label("网络异常，请稍后重试。", "Network error. Please check your connection and retry."),
    "timeout": label("提交超时，请稍后重试。", "The request timed out. Please retry later."),
    "contact_required": label(
        "反馈服务要求填写联系方式，请填写邮箱后重试。",
        "The feedback service requires a contact email. Please add one and retry.",
    ),
    "description_too_short": CONTENT_REQUIRED,
    "description_too_long": CONTENT_TOO_LONG,
    "feature_name_required": FEATURE_TITLE_REQUIRED,
    "feature_name_too_long": label(
        "功能名称过长，请精简到 100 字以内", "The feature name is too long; please keep it under 100 characters"
    ),
    "contact_invalid": CONTACT_INVALID,
    "payload_too_large": label("提交内容过大，请稍后重试。", "The submission is too large. Please retry later."),
    "disabled": label("反馈功能暂未开放，请稍后再试。", "Feedback is currently unavailable; please try later."),
}


def error_text(code: str, retry_after_seconds: int = 0) -> Localized:
    """Map an error code to a localized message; unknown codes share a generic one."""

    if code == "rate_limited":
        if retry_after_seconds > 0:
            return label(
                f"提交过于频繁，请 {retry_after_seconds} 秒后再试。",
                f"Too many submissions. Retry in {retry_after_seconds}s.",
            )
        return label("提交过于频繁，请稍后再试。", "Too many submissions. Please retry later.")
    return ERROR_TEXTS.get(code) or label("提交失败，请稍后重试。", "Submission failed. Please retry later.")
