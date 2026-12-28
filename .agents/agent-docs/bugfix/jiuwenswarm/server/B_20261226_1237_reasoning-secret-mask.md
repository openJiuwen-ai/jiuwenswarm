---
id: B_20261226_1237_reasoning-secret-mask
title: 对话界面的思考内容原样显示模型复述的密码和密钥，AgentServer 出站思考文本增加敏感信息脱敏
type: B
author: yuzengjie01
author_email: yuzengjie@huawei.com
modules:
  - agent-server
files:
  - jiuwenswarm/common/reasoning_secret_mask.py
  - jiuwenswarm/common/config.py
  - jiuwenswarm/resources/config.yaml
  - jiuwenswarm/server/runtime/agent_adapter/reasoning_display_mask.py
  - jiuwenswarm/server/runtime/agent_adapter/stream_projection.py
  - jiuwenswarm/server/wire_truncate.py
  - tests/unit_tests/agentserver/test_reasoning_display_mask.py
designs: []
design_note: 只在 AgentServer 出站展示副本上脱敏，不改模型上下文与历史落盘，属于局部修复，无独立设计文档
---

# 对话界面的思考内容原样显示模型复述的密码和密钥

## 现象与根因

模型推理时常复述刚读到的配置，例如 `password: Abc12345xy`、`mysql://root:Root123456@host`、`登录密码是 zXc987vbn`。
这些文字随 `chat.reasoning` 帧原样发给客户端，界面的思考区域直接显示明文；刷新后历史回放里的 `reasoning_content`
再次显示明文。

1. AgentServer 对思考文本不做处理。
2. 已有的网页出站脱敏（agent-security 的流式脱敏库加 agent-gateway 的接线）默认关闭、没有口令类规则，
   而且作用于网页通道的全部出站文本，打开后最终回答里的手机号、邮箱也会被打码，不适合默认开启。

## 解决方案

只修改 jiuwenswarm，在 AgentServer 出站位置对思考文本的展示副本脱敏。历史落盘、送给模型的上下文和最终回答不变。

- **复用现有脱敏**：核心规则直接调用 `jiuwenswarm/common/utils.py` 的 `mask_sensitive`，即日志和配置展示共用的
  脱敏函数。它未覆盖的情况由 `jiuwenswarm/common/reasoning_secret_mask.py` 补充：URL 里的口令或令牌、
  `Bearer`/`Basic` 后的令牌、键名不带引号而值带引号且含空格的口令、全角冒号或等号的键值对、
  中文口令（`密码是x`）、紧贴中文的邮箱、PEM 私钥的头部和主体行。
  命中内容显示为 `＊＊＊＊`，不用半角星号，避免和模型写的 Markdown 加粗混淆。
- **流式处理**：文本只在不会切断秘密的位置放行，即空白和中英文标点之后；键与值之间、命令行参数名与值之间、
  URL 的用户信息内、引号内、未结束的私钥块内不放行。因此秘密无论怎样被分块，脱敏结果都与整段文本一致。
- **接线**：`reasoning_display_mask.py` 在一轮请求内按输出流（主 Agent、各团队成员）分别处理；
  `StreamResponsePipeline` 产出的每一帧都经过它，结束思考段的帧之前先带出被按住的文本。
  `wire_truncate.py` 让 `history.get` 回放、附件重放、团队历史和管理面历史里的思考文本同样脱敏。
- **开关**：默认关闭。开启方式是在 `config.yaml` 写 `reasoning_secret_mask.enabled: true`，
  或设置环境变量 `JIUWENSWARM_REASONING_SECRET_MASK_ENABLED=true`。环境变量为非空值时优先，
  为空时以配置项为准；配置缺失或无法读取时保持关闭。

### 已知限制

- 没有字段名或格式特征的裸密码无法识别。
- 复用 `mask_sensitive` 会带来一些多打码：键名后的环境变量名、`${...}` 引用、路径也会被替换；
  文本中的 JSON 片段在整段脱敏时会被重新序列化，空格被去掉。
- 工具参数、工具结果和最终回答不经过这层脱敏。

## 回归证据

环境：Windows、Python 3.11，使用 develop 依赖的虚拟环境，命令为 `python -X utf8 -m pytest <路径> -p no:cacheprovider --no-cov`。

- `tests/unit_tests/agentserver/test_reasoning_display_mask.py`：23 项通过。覆盖各类规则的整段脱敏结果、
  分块大小为 1/7/64 时流式输出不含任何秘密（含带逗号的 URL 口令和带单引号且含空格的口令）、
  带引号的长口令在闭合引号到达前不放行、结束思考段的帧才带出文本、
  开关默认关闭且环境变量优先、历史回放只脱敏思考文本、经过 `StreamResponsePipeline.run` 的思考帧被脱敏而落盘仍是原文。
- 相关既有用例（`test_request_stream_components.py`、`test_unified_evolution_adapter.py`、`test_wire_truncate_*.py`、
  `test_history_*.py`、`test_history_service.py`、`test_front_phase1.py` 等）连同新增用例合计 384 项通过。
- 另用脚本把含各类秘密的片段随机拼接成 600 段文本，按 4 种分块方式流式处理，共 2400 条流，
  未发现整段脱敏会隐藏、而流式输出中出现的秘密片段。

未运行完整测试套件；未在真实服务上做端到端验证。
