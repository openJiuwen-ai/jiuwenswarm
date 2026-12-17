# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Public SkillHub upload errors. Never persist echoed user input from Hub diagnostics."""

from __future__ import annotations

import re

HUB_ERRORS = frozenset({
    "checksum_required", "checksum_mismatch", "invalid_file_format", "invalid_version",
    "invalid_plugin_structure", "invalid_plugin_config", "invalid_skill_md", "zip_too_large",
    "invalid_agent_plugin_manifest", "invalid_agent_plugin_capability", "invalid_agent_mcp",
    "invalid_manifest_json", "missing_persona", "dangerous_content", "invalid_visibility",
    "unauthorized", "permission_denied", "plugin_not_found", "version_conflict", "version_exists",
    "plugin_name_exists", "plugin_type_immutable", "file_too_large", "rate_limited",
    "visibility_immutable", "skill_name_immutable", "plugin_type_publish_disabled",
    "plugin_id_mismatch", "manifest_validation_failed", "skill_limit_exceeded",
    "skill_review_model_not_configured", "agentos_scan_not_configured", "storage_error",
    "internal_error", "invalid_oauth_provider", "app_version_mismatch", "validation_error",
})

# SkillHub reuses a single error code for multiple validation rules. Only capture
# schema names and numeric limits, never paths, submitted values, or YAML snippets.
_FIELD = r"(?:name|version|display_name|description|runtime\.type|metadata(?:\.author|\.tags(?:\[[0-9]{1,6}\])?)?)"
_LIMIT = r"(?P<limit>[0-9]{1,10})"
_RULES = {
    "invalid_plugin_config": (
        ("detailBytes", rf"详情描述超过数据库字段上限（最大\s*{_LIMIT}\s*字节）"),
        ("configRequired", rf"配置文件格式错误或缺失：(?:缺少必需的 )?(?P<field>{_FIELD}) (?:必填|字段)"),
        ("configLength", rf"(?:plugin\.yaml 中|skill 插件) (?P<field>{_FIELD}) 长度不得超过 {_LIMIT} 个字符"),
        ("tagCount", rf"metadata\.tags 数量不得超过 {_LIMIT} 个"),
        ("tagComma", r"metadata\.tags\[(?P<index>[0-9]{1,6})\] 不得包含逗号"),
        ("tagEmpty", r"metadata\.tags\[(?P<index>[0-9]{1,6})\] strip 后不得为空"),
        ("tagType", r"metadata\.tags(?:\[\d+\])? 必须为字符串"),
        ("runtimeType", r"不支持的 runtime\.type"),
        ("configName", r"name 必须(?:使用小写字母|符合)"),
        ("invalid_version", r"version 必须符合"),
        ("configMapping", r"根结构必须为 mapping|plugin\.yaml must be a mapping"),
        ("missingConfig", r"缺少 plugin\.yaml"),
        ("mcpVersion", r"裸 agent-mcp 发布须提供 version"),
        ("yamlAliases", rf"YAML 别名/锚点数量超过上限（最大 {_LIMIT}"),
        ("yamlNodes", rf"YAML 节点数量超过上限（最大 {_LIMIT}"),
        ("yamlDepth", rf"YAML 嵌套深度超过上限（最大 {_LIMIT} 层"),
        ("yamlScalar", rf"YAML 标量字符串长度超过上限（最大 {_LIMIT} KB"),
        ("configKB", rf"plugin\.yaml 超过大小上限（最大 {_LIMIT} KB）"),
        ("configEncoding", r"plugin\.yaml 编码必须为 UTF-8"),
        ("yamlParse", r"解析失败"),
    ),
    "invalid_skill_md": (
        ("frontmatterLength", rf"frontmatter (?P<field>name|description) 长度不得超过 {_LIMIT} 个字符"),
        ("frontmatterType", r"frontmatter (?P<field>name|description) 必须为字符串"),
        ("frontmatterDescription", r"description 必填"),
        ("frontmatterKB", rf"frontmatter 超过大小上限（最大 {_LIMIT} KB）"),
        ("frontmatterFence", r"frontmatter 格式错误：.*---"),
        ("frontmatterMapping", r"根类型必须为 mapping"),
        ("skillEncoding", r"SKILL\.md 编码必须为 UTF-8"),
        ("configName", r"name 格式不符合 skill slug"),
        ("skillNameMismatch", r"frontmatter name .*不一致"),
        ("rolesList", r"roles 必须为列表"),
        ("rolesMinimum", rf"roles 至少需要 {_LIMIT} 个条目"),
        ("roleId", r"roles\[(?P<index>[0-9]{1,6})\] 缺少有效的 id"),
    ),
    "invalid_plugin_structure": (
        ("missingSkillFile", r"缺少 .*/SKILL\.md"),
        ("skillDirectory", r"非隐藏.*子目录"),
        ("skillNameMismatch", r"skill 子目录名 .*不一致"),
        ("multipleConfigs", r"只能包含一个市场外层 plugin\.yaml"),
        ("zipPath", r"插件包含(?:非法条目名|绝对路径|Windows 盘符|路径穿越|符号链接)|资产包路径非法"
                    r"|illegal zip entry path|zip path escapes destination|symlink_entry_forbidden"),
        ("duplicatePath", r"重复文件路径"),
        ("emptyPackage", r"内层载荷为空"),
        ("packageLayout", r"无法识别资产包布局|(?:asset|skill)_layout_unrecognized"),
        ("wrapUnsupported", r"不支持对该类型资产自动包装|asset_type_not_supported"),
        ("invalid_file_format", r"资产包解压失败|not a valid zip file|zip member size mismatch|有效的 ZIP 格式"),
        ("file_too_large", r"zip file exceeds maximum size"),
        ("skillNameLength", rf"skill name invalid or longer than {_LIMIT}"),
        ("configName", r"(?:asset|skill) name must (?:match|use)"),
        ("skillNameMismatch", r"frontmatter name must equal plugin\.yaml name"),
        ("frontmatterName", r"frontmatter name is required"),
        ("frontmatterDescription", r"description (?:must be non-empty|is required)"),
        ("skillDescriptionLength", rf"description must be at most {_LIMIT} characters"),
        ("invalid_version", r"version must be semver"),
        ("previewSize", rf"preview\.png 压缩后仍超过 {_LIMIT} MB"),
        ("imageSize", rf"\.png 大小超过上限（最大 {_LIMIT} MB）"),
        ("imagePixels", rf"像素尺寸过大（最大 {_LIMIT} 百万像素）"),
        ("invalidImage", r"不是有效的 PNG 文件"),
        ("imageProcessor", r"运行环境缺少 Pillow"),
    ),
    "file_too_large": (
        ("fileMB", rf"文件大小超过限制（最大\s*{_LIMIT}\s*MB）"),
        ("wrappedSize", r"覆盖发布信息后的制品超过大小限制"),
    ),
    "zip_too_large": (
        ("zipEntries", rf"条目数超过上限（最多 {_LIMIT} 个条目）"),
        ("zipMB", rf"总量超过上限\s*（{_LIMIT} MB）"),
        ("zipRatio", rf"上限 {_LIMIT}:1"),
    ),
    "skill_limit_exceeded": (
        ("skillQuota", rf"已发布 (?P<used>[0-9]{{1,10}}) 个 Skill，达到发布上限（最多 {_LIMIT} 个）"),
    ),
    "plugin_name_exists": (("sameNameOtherType", r"但现有 plugin_type 为"),),
    "manifest_validation_failed": (("ambiguousPlugin", r"存在多个同名且同类型插件"),),
}


# The native ZIP wrapper may rethrow archive or manifest errors as structure errors.
_RULES["invalid_plugin_structure"] += _RULES["zip_too_large"] + _RULES["invalid_plugin_config"]
# Some deployments only report error_message or a generic validation_error.
_RULES["validation_error"] = _RULES["hub_request_failed"] = tuple(
    dict.fromkeys(rule for rules in _RULES.values() for rule in rules)
)


def upload_guidance(code: str, message: object) -> tuple[str, dict[str, str]]:
    """Resolve ambiguous Hub validation errors independently of the browser language."""
    if isinstance(message, str):
        for key, pattern in _RULES.get(code, ()):
            match = re.search(pattern, message[:1024])
            if match:
                return key, match.groupdict()
    return "", {}


def valid_upload_guidance(code: str, key: object, params: object) -> bool:
    """Only the parameters declared by the matched rule may enter durable records."""
    if not isinstance(key, str) or not isinstance(params, dict):
        return False
    for reason, pattern in _RULES.get(code, ()):
        if key == reason and params.keys() == re.compile(pattern).groupindex.keys():
            return all(
                isinstance(value, str) and re.fullmatch(_FIELD if name == "field" else r"[0-9]{1,10}", value)
                for name, value in params.items()
            )
    return False
