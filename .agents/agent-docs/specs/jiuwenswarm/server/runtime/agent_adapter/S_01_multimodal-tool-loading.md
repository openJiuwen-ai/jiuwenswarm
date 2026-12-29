---
title: Work / Code 多模态工具加载契约
author: null
author_note: 历史作者待确认；缺少原 owner 和可靠创建署名
id: S_01_multimodal-tool-loading
type: S
modules:
  - jiuwenswarm/agents/harness/common/prompt
  - jiuwenswarm/agents/harness/common/rails
  - jiuwenswarm/agents/harness/common/tools
  - jiuwenswarm/agents/harness/code
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/agents/harness/common/prompt/user_prompt_builder.py
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
---

# Work / Code 多模态工具加载契约

| 项 | 值 |
| --- | --- |
| 类型 | spec |
| 关联模块 | `jiuwenswarm/server/runtime/agent_adapter`、`jiuwenswarm/agents/harness/common/prompt`、`jiuwenswarm/agents/harness/common/rails`、`jiuwenswarm/agents/harness/code`、`jiuwenswarm/agents/harness/common/tools` |
| 最近一次修订日期 | 2026-12-24 |
| 关联 feature | [F_20261210_1702_request-time-runtime-attachment](../../../../../feature-impl/F_20261210_1702_request-time-runtime-attachment.md) |
| 修复依据 | [B_20261026_1602_code-multimodal-loading](../../../../../bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261026_1602_code-multimodal-loading.md) |

## 范围与配置来源

本规约定义 Work 和默认 Code 的应用层多模态工具装配及配置热更新。底层模型协议、媒体下载限制和工具输入 Schema 继续由现有工具实现负责。

`config.yaml` 的 `models.vision/audio/video` 是理解模型配置来源，接受 `model_config` 或 `model_client_config`。API key、地址、模型名与 provider 必须完整。能力开关依次读取 `VISION_ENABLED` / `AUDIO_ENABLED` / `VIDEO_ENABLED` 环境变量、模型块的 `enabled`；缺省时完整的旧模型配置视为启用。只有开关与配置检查同时通过，才装配对应工具组。解析及环境映射复用 `multimodal_config.py` 和适配器的模型配置构建方法。

生成能力保持 Work 原有配置条件：图片生成检查映射后的 `IMAGE_GEN_API_KEY`；视频生成和可视化生成分别检查现有 enabled / configured 判定。此规约不新增 provider 或模型支持。

## 工具集合与边界

| 能力 | 工具组 |
| --- | --- |
| 视觉理解 | `image_ocr`、`visual_question_answering` |
| 音频理解 | `audio_transcription`、`audio_question_answering`、`audio_metadata` |
| 视频理解 | `video_understanding` |
| 图片生成 | `generate_image` |
| 视频生成 | `generate_video`、`check_video_status` |
| 可视化生成 | `generate_visual` |

- **I-1：** 相同能力配置下，Work 与默认 Code 必须采用相同的工具组、构建条件及工具实现。提示词语言仍使用各模式既有规则。
- **I-2：** 默认 Code 的多模态工具不依赖 `modes.code.tools` 声明；旧列表中的多模态条目必须去重。该列表继续选择普通 Code 工具。
- **I-3：** 默认配置转换器生成的工具 bundle 通过 `include_multimodal=True` 启用公共装配。调用方自定义 bundle 缺省不启用；显式指定的多模态名称仍复用公共工厂。调用方自定义 Spec 不因配置热更新而扩展或替换工具集合。
- **I-4：** 所有装配路径保留已有工具 ownership 和 Agent 权限边界。视觉／音频实例使用 owner 作用域；共享工具仍使用共享注册，禁用单个会话的能力不得删除其他会话依赖的共享资源。

## 模型请求中的用户消息

对提供 HTTP(S) 地址的 `files.uploaded_images` 条目，Work 和 Code 优先使用可渲染的本地图片路径。没有可用的本地图片记录时，在 `images/image` 中保留 `url` 和可选的 `filename`。同一地址只列一次。远程引用不计入原生图片注入数量，渲染请求时不下载图片。

内置 Work、Code 主 Agent 在最终模型上下文窗口中将普通用户消息的 `type` 和 `origin_kind` 放到问题后的 `runtime.user_origin` 附件 section。首次出现发送当前值，其后仅在 section 新增、内容变化或移除时由 Core 生成增量。模型窗口中存在可核对的来源附件时，纯文本请求直接发送原文。缺少该附件时，在 `<request_context>` 保留这两个字段。模型侧普通查询省略 `source`、时间戳和默认回复语言值 `auto` 或 `match`。显式指定的回复语言在请求元信息中保留。回复语言字段缺省或为 `auto` 时跟随本轮用户指令；材料不决定回复语言。定时任务和跨会话消息继续使用各自的信封。请求时间由 `runtime.setting` 附件携带。上传文件、图片引用和用户指定的 Skill 在请求元信息中分别保留为 `files_updated_by_user`、`images` 和 `skills_to_use`。会话历史继续保存原 JSON 信封供权限和记忆逻辑读取。

原生图片块和用户文本在同一条用户消息中按顺序发送。本轮输入无法识别为普通用户信封时，沿用旧版多模态格式发送该消息及其原生图片块。视觉工具回退时，图片路径和现有工具指引用于该消息的请求元信息中的 `images` 和 `image_tool_context`。系统动态附件的顺序见[渐进式工具发现规约](../../../agents/harness/common/tools/S_01_tool-discovery-language.md)。

## 生命周期和失败行为

内置 JiuwenMemory SDK 独立透传每组已启用且完整的模型配置，音频为 `asr_*`、视频为 `video_*`，部署配置可以补齐另一组。Work/Code/Team 公共装配在首次创建共享 Runtime 前准备媒体配置；配置明确为完全访问（`permissions.enabled=false`，非 auto）且存在媒体模型配置时，自动创建并授权当前用户／租户的 `get_agent_sessions_dir()`，按 org、space、user、agent、session 精确绑定。无需已有上传文件，之后创建的会话目录自动落入该授权范围。该授权覆盖整个 sessions 子树的合法视频文件，不仅限于当前会话或 uploads 目录；不覆盖其他用户／租户根目录，也不改变记忆的 project/team 过滤。

Work 的本地调用仍检查运行期权限覆盖及自动审批状态；沙箱调用显式传入空媒体覆盖，公共装配不再自动补入。部署者显式配置的导入目录保留，在允许自动授权时追加稳定 sessions 绑定；无部署目录时保留原工作区授权。只增加会话／上传目录不会改变媒体配置指纹，也不新增 Runtime、看门狗或文件副本。

SDK 按文档根复用 Runtime，首份模型与授权配置持续有效。Rail 指纹可触发重建，但借用同一个存活 Runtime 不会热更新其模型或授权。修改模型、权限或身份后若需要底层配置生效，应释放该根目录全部借用者后重新装配，或重启 Swarm；本修复不增加热更新能力。

初始装配按能力组构建并注册。构建异常时记录警告并跳过该组；组内注册异常时还需清理本组已尝试的 owned 注册，其他组仍可装配。该降级行为不代表模型调用成功。

热更新复用相同工具组：启用后注册并加入能力管理器；禁用后移除本 Agent 的工具卡和能力；更新视觉／音频模型参数时保留已注册实例。默认 Code 同步维护 Spec build context 的实例记录和 `deep_config.tools`，供后续全量配置替换及回滚使用。

工具构建失败不得视为能力禁用。局部热更新保留失败组的当前实例、工具卡和注册记录，同时允许其他组正常更新；显式禁用能力时仍必须移除该组。

候选 Spec 构建不得提前替换适配器的当前多模态实例记录。默认 Code 全量替换时，多模态构建或注册异常必须中止候选并清理其已尝试的 owned 注册，包括失败前完成注册的其他组；再沿用 Code 既有回滚流程恢复旧配置、旧实例和旧注册。成功后才接管新实例。共享工具注册按进程共享语义保留。

## 验证索引

- 工具集合、旧列表兼容、定制 Spec、实际调用与组内失败：`tests/unit_tests/agentserver/test_code_adapter_multimodal_tools.py`。
- 开关热更新和实例参数刷新：`tests/unit_tests/agentserver/test_multimodal_capability_hot_reload.py`。
- Spec 全量重载与失败回滚：`tests/unit_tests/agentserver/test_code_spec_reload.py`。
- 配置解析和 ownership：`tests/unit_tests/agents/harness/test_multimodal_config.py`、`tests/unit_tests/agentserver/test_deep_adapter_tool_ownership.py`。
- 用户原文与请求元信息、原生图片和视觉工具回退、会话历史兼容：`tests/unit_tests/agents/harness/test_native_image_run_context.py`。
- 内置记忆 SDK 装配、目录和身份边界、配置变更重建：`tests/unit_tests/agentserver/memory/test_jiuwen_rail_builder.py`。

## 视频记忆直接写入

聊天视频继续经 document.persist 保存原字节，由服务端复核当前会话 uploads 路径并生成
可信 file URI；附件使用说明按回合语言输出中英文。上传不自动表示用户请求记忆。

保留 agent_memory_video_submit 名称以兼容调用方，实际语义为等待 MemoryAPI.add_async
完成同一 Engine.write 链路，返回 success/status/written/unit_ids，无 accepted/job_id。
新会话不注册 agent_memory_video_status。旧历史任务回执仍可回放，不代表新请求创建任务。
超时、取消、部分写入须如实交付，未知提交结果先对账，不自动重试。
工具分发、项目绑定、Scope 和媒体根授权保持原有边界。普通 Work SDK 提供此工具，
Code/Team 的工具集合沿用各自场景，不因附件提示词推断工具可用。


托管 HTTP 的装配和工具补注册见 [S_04](S_04_coding-document-memory.md)。

Swarm 记忆入口打开同一服务的 Portal，聊天视频与 Portal 上传共用视频资源库和图片归档。Portal 解析返回实际 add 结果，截图/雪碧图维护不重复解析；模型及权限变更后的装配仍遵循重启边界。


Swarm 设置中的图片、视频、音频连接或音视频开关发生变化时，托管服务通过既有配置服务更新 Portal 及后续媒体请求；Portal 重新读取或重新打开配置页后显示最新值。以来源指纹识别变化，未变化的 Swarm 配置不覆盖 Portal 的单独修改；下一次 Swarm 对应项变化优先。Embedding 独立保存，Portal 不反向修改 Swarm。未保存草稿保留，版本冲突须先重新读取。
