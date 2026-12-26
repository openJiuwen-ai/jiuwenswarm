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
  - tests/unit_tests/common/test_reasoning_secret_mask.py
  - tests/unit_tests/agentserver/test_reasoning_display_mask.py
designs: []
design_note: 修复只落在 AgentServer 出站展示副本，不改变模型上下文与历史落盘，属于局部新增能力，未单独立项设计文档
---

# 对话界面的思考内容原样显示模型复述的密码和密钥

## 现象与影响

模型在推理过程中会复述它读到的配置、环境变量或用户输入，例如 `password: Abc12345xy`、`mysql://root:Root123456@host`、
`登录密码是 zXc987vbn`。这些文字随 `chat.reasoning` 帧原样发给客户端，界面的思考区域直接显示明文；刷新页面后，历史回放
里的 `reasoning_content` 再次显示同样的明文。v0.2.9.beta5 上可直接观察到该现象。

受影响的是所有展示思考内容的入口（Web、TUI、Process CLI 等）以及 `history.get` 回放。最终回答、工具参数和工具结果不在
本次范围内。

## 根因

1. **AgentServer 对思考文本不做任何处理。** `chat.reasoning` 帧从 `StreamResponsePipeline` 产出后直接发给客户端，
   `reasoning_content` 也随历史记录原样回放。
2. **已有的网页出站脱敏默认不生效。** 流式脱敏库在 agent-security 仓（`foundation/security-mask`），接线在 agent-gateway 仓
   （2026-12-11 合入，此前发布的版本都不包含）。它由 `sensitive_mask.enabled` 控制，默认关闭；develop 的配置模板没有这一段，
   个人版也没有开关入口，默认规则里没有口令类规则。该能力作用于网页通道的全部出站文本，打开后最终回答里的手机号、邮箱
   也会被打码，因此不适合作为默认开启的修复。
3. **流式脱敏库按分隔符切段匹配。** 命中段只要含有空格、冒号或中文就无法在实时流里命中，`password: x`、`密码：x` 这类
   写法只在整段文本上生效。

## 解决方案

只修改 jiuwenswarm：在 AgentServer 的出站位置对思考文本的展示副本脱敏，模型上下文和历史文件保持原文。

### 规则

| 类别 | 识别内容 | 显示效果 |
| --- | --- | --- |
| 键值形式的口令 | `password`、`secret`、`token`、`api_key`、`authorization` 等键名，后接 `:`、`：` 或 `=`，值可带引号 | 保留键名，值整体替换为 `＊＊＊＊` |
| 中文口令 | `密码`、`口令`、`密钥`、`私钥` 等后接 `是`、`为`、`:`、`：`、`=` | 保留键名，值整体替换 |
| 认证头 | `Bearer`、`Basic`、`token` 等方案词后的凭据 | 保留方案词，凭据整体替换 |
| 连接串口令 | `scheme://user:pwd@host` 中的口令，以及 `scheme://<token>@host` 中的令牌 | 保留用户名和主机，口令整体替换 |
| 私钥块 | `-----BEGIN ... PRIVATE KEY-----` 到 `-----END ... PRIVATE KEY-----` | 整块替换 |
| 固定格式凭据 | `sk-`/`rk-`/`pk-`/`ak-` 前缀密钥、JWT、AWS `AKIA`/`ASIA`、阿里云 `LTAI`、GitHub、Slack、Google `AIza` 令牌 | 保留前 3 位和后 4 位 |
| 个人信息 | 邮箱、中国大陆手机号、身份证号 | 保留前 3 位和后 4 位 |

不算秘密的值保持原样：环境变量名（`DB_PASSWORD`）、引用（`${DB_PASSWORD}`、`<your-password>`）、`null`/`true`/`false`、
函数调用（`password = getpass()`）、`pwd:` 后的工作目录路径。中文口令的"是/为"写法只处理长度不小于 4 且含数字的值，
避免把"密码是用于登录的"这类句子打码。

### 实现要点

- `jiuwenswarm/common/reasoning_secret_mask.py`：规则、整段脱敏 `mask_reasoning_text`、流式脱敏
  `ReasoningSecretStreamMasker`、历史记录脱敏 `mask_reasoning_record`；开关在 `jiuwenswarm/common/config.py` 的
  `get_reasoning_secret_mask_enabled`。
- 流式脱敏每次只放行"后续文本不再能改变"的部分：缓冲区末尾 48 个字符内的内容、以及尚未结束的命中不放行；对完整文本
  会被拒绝的候选（例如还没写完的 `${DB_PASSWORD`）同样按住，避免截断后把残缺的前缀当成口令。无空白且长度超过 2048 的
  未结束口令强制收尾并丢弃其后继字符，保证缓冲区有界。对自然文本，分块输出的拼接结果与整段脱敏结果逐字符一致。
- `jiuwenswarm/server/runtime/agent_adapter/reasoning_display_mask.py`：一轮请求一个实例，按输出流（主 Agent、各团队成员）
  分别维护脱敏状态。`chat.delta`、`chat.final`、`chat.tool_call` 等结束思考段的事件会先带出被按住的文本；`context.usage`
  这类可能插在思考段中间的事件不会拆断正在到达的秘密。
- `stream_projection.py`：`_consume` 产出的每一帧先经过 `mask_reasoning_frames`；一轮结束时由 `release_reasoning_frames`
  补发剩余文本。没有思考内容的请求不读取开关。
- `wire_truncate.py`：`_sanitize_history_record_for_wire` 与 `split_history_record_for_stream` 对 `chat.reasoning` 的
  `content` 和各类记录的 `reasoning_content` 脱敏，覆盖 `history.get`、附件重放、团队历史和管理面历史读取。

### 决策

- **默认关闭，按需开启。** 开启方式有两种：在 `config.yaml` 写 `reasoning_secret_mask.enabled: true`，或设置环境变量
  `JIUWENSWARM_REASONING_SECRET_MASK_ENABLED=true`。环境变量设为非空值时优先，适合 `config.yaml` 只读的部署，并且这种
  情况下不读取配置文件；取值为空时交给配置项。配置缺失或无法读取时保持关闭。写法与 PTC 开关
  （`JIUWENSWARM_PTC_ENABLED` 与 `ptc.enabled`）一致。
- **只在 AgentServer 处理，不改 agent-security 的流式脱敏库。** 库的切段匹配限制由本仓的流式脱敏实现绕开。
- **口令整体隐藏，不保留首尾字符。** 凭据和个人信息沿用网页脱敏库"保留前 3 后 4"的展示习惯。
- **展示有少量滞后。** 开启后，思考文本比模型输出滞后不超过 48 个字符，思考段结束时补齐。

### 已知限制

- 前后没有任何字段名或格式特征的裸密码无法识别，需要靠凭据管理避免密码进入模型上下文。
- 与其他字符粘连的凭据（如密钥紧跟在字母后面）不被识别，这是正则规则的固有边界。
- 工具参数、工具结果和最终回答不经过这层脱敏；网页通道可另外打开 `sensitive_mask` 开关。
- 开启后，管理面读取历史时看到的思考文本同样已脱敏。

## 回归证据

环境：Windows、Python 3.11，使用 develop 依赖的虚拟环境，命令为 `python -X utf8 -m pytest <路径> -p no:cacheprovider --no-cov`。

- 两个新增测试文件 `tests/unit_tests/common/test_reasoning_secret_mask.py` 与
  `tests/unit_tests/agentserver/test_reasoning_display_mask.py`：434 项通过。覆盖各类规则的整段脱敏结果、分块大小从 1 到 200
  时分块输出与整段输出一致、随机拼接文本的流式脱敏、强制收尾、开关的默认值与环境变量优先级、配置无法读取时保持关闭、
  开关打开后经过 `StreamResponsePipeline.run` 的思考帧确实脱敏且落盘的仍是原文、历史回放与切片、团队成员分流。
- 同批运行的相关既有用例 `test_request_stream_components.py`、`test_unified_evolution_adapter.py`、`test_wire_truncate_*.py`、
  `test_split_history_record_for_stream.py`、`test_history_get_stream_split.py`、`test_history_payload_limits.py`、
  `test_client_attachments_attach.py`、`test_front_history_stream_resilience.py`、`test_history_service.py`、
  `test_config_template_key_coverage.py` 等：连同新增用例合计 716 项通过。
- 用隔离的数据目录和真实的配置加载做了一次冒烟：模板默认关闭；环境变量为 `1` 或 `true` 时开启；配置项为 `true` 时开启；
  配置项为 `true` 而环境变量为 `0` 时关闭；环境变量为空时以配置项为准。
- `tests/unit_tests/test_config.py::test_fresh_workspace_init_does_not_create_logs_in_working_directory` 与
  `tests/unit_tests/common/test_common_regressions.py::test_extended_path_preserves_non_windows_relative_paths` 在未改动的
  develop 检出上同样失败，属于本机环境问题，与本次修改无关。

未运行完整测试套件；未在真实服务上做端到端验证。
