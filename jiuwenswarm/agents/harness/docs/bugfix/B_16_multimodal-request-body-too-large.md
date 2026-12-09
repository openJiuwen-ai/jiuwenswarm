# B_16 — read_file 多张大图 base64 后超模型网关请求体上限：整轮 413 且重试必现

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_16 / multimodal-request-body-too-large |
| 日期 | 2026-12-03 |
| 严重程度 | 高（OfficeAce 线上任务整轮失败，用户重试 5/5 全部同错；所有用原生看图 + 多图任务的会话均可能触发） |
| 范围 | `jiuwenswarm/agents/harness/flash/tools/flash_read_tool.py`、`.../common/rails/multimodal_image_rail.py`、`.../common/multimodal/image_budget.py`（新增）、`jiuwenswarm/agents/swarm/config_specs.py`、`jiuwenswarm/server/runtime/agent_adapter/deep/model_factory.py`、`jiuwenswarm/resources/config.yaml` |
| 关联 spec | [[S_22]]（本修复新增 N12 请求体预算与 N13 请求体超限降级重试；S_22 同轮修订至 2026-12-03） |
| 关联测试 | `tests/unit_tests/agents/harness/flash/tools/test_flash_read_tool_image_budget.py`、`tests/unit_tests/agents/harness/common/rails/test_multimodal_image_rail_request_too_large.py`、`tests/agents/swarm/test_team_multimodal_image.py`、`tests/unit_tests/test_resource_config.py` |

## 现象与影响

OfficeAce「主持稿撰写」任务（2026-12-01，会话 `officeclaw_bf565496…`，错误参考号
E-1201-1113-c19e）：用户上传 27 页扫描版 PDF，agent 用 pypdfium2 把每页渲染成 1600×900
PNG 后，一次 `read_file` 读入 9 张（合计 14.3MB）。下一次模型调用被网关以
`413 Request Entity Too Large` 拒绝：

- `llm.log`：`llm_call_error … APIStatusError: Error code: 413`，共 5 次；
- `runner.log`：`ON_MODEL_EXCEPTION … NotifyingLLMRetryRail=0.1
  ContextOverflowRecoveryRail=0.1`——两条恢复链各只跑了 0.1ms，都没接管；
- 图片留在会话历史里，用户重试 4 次每次原样重放同一批图片，5/5 全部 413；
- `chat.error` 帧不带结构化 code，host 按 `errorKind=stream_error` 归为
  OA.05000010「响应中断，可能因为电脑休眠或网络不稳定」，把确定性失败说成网络抖动。

发送侧预算日志是直接证据：`[inject_image_content] … max_total_bytes=0 … evicted=1
existing=9 … visible=8`——张数预算（8）裁掉了 1 张，字节预算为 0（不限），
8 张共 12.2MB 原图（base64 约 16.2MB）原样发出。

同源的第二个现象（2026-12-03，`thread_mx6ynwq44jxutvx3`）：读 11 张桌面图片时，每次
`read_file` 最多附带 10 张、窗口只保留 8 张，最早 3 张立刻被淘汰；模型发现后逐张重读，
每读进一张又挤掉一张，追了 7 轮、多耗约 62% 的输入 token。

## 关联契约

- [[S_22]] N5（预算与降级可追溯）：单次请求受总字节 / 视觉 token / 张数三预算约束，超出按
  最老优先降级为状态行。
- [[S_22]] N11（图片上游不安全降级重试）：`on_model_exception` 识别 `image_url unsafe`
  后摘图 + `request_retry(0)`，同一 ctx 只降级一次。
- [[S_07]] N9（溢出检测三级判定）：`status_code == 413` 直接判为上下文溢出。

## 根因与修复决策

### 根因（四层，缺一层修复都会留尾巴）

1. **没有请求体字节闸门**：出厂 `react.multimodal_image_budget = 0`（不限），且三处装配点
   在配置缺项时都用 `.get(key, 0)` / `None` 回落——rail 把两者都当成"不限"。只有张数预算
   生效，裁 1 张后仍是 12MB。
2. **单图上限过高，且 PNG 缩小后反而膨胀**：agent-core 的 `READ_IMAGE_MAX_BYTES` 是
   3.6MB，缩小链路对超尺寸的调色板 PNG 重新编码成**真彩 PNG**（PNG 不在 JPEG 质量
   阶梯内）。实测 1654×2339 的页面图从 0.24MB 变成 0.71MB，6 页合计 3.1MB 的文件发送时
   变成 9.7MB。现场 1600×900 的 PNG 未超 2048px，根本不缩，每张仍是 2MB。
3. **`read_file` 单次可附带的图片数与窗口不一致**：工具说明写"最多 10 个文件"，窗口只留
   8 张，超出的图立刻被淘汰却仍占用了一次调用。
4. **413 不被任何恢复链接管**：agent-core 把上游异常包成 `BaseError(181001)`，外层不带
   `status_code`；`ContextOverflowRecoveryRail._is_context_overflow_error` 只看
   `exc.status_code` 与 8 个关键词（不含 `error code: 413`），返回 False；
   `NotifyingLLMRetryRail` 只认 repeat / stream_timeout / transient_invoke。

### 决策

| # | 改动 | 位置 |
|---|---|---|
| 1 | 单图上限统一为 1 MB：`FlashReadFileTool.READ_IMAGE_MAX_BYTES`（read_file 路径，类属性覆盖 agent-core 的 3.6 MB）与 `image_processing._MAX_VISION_INLINE_IMAGE_BYTES`（对话上传路径，原 10 MB）；超限 PNG 经缩小链路转 JPEG | `flash/tools/flash_read_tool.py`、`common/multimodal/image_processing.py` |
| 2 | 字节预算默认 0 → 6 MiB、张数预算缺项 → 8；新增 `resolve_multimodal_image_total_bytes` / `resolve_multimodal_image_max_count` 统一三处装配点的缺项回落 | `image_budget.py`、`config.yaml`、`config_specs.py`、`model_factory.py` |
| 3 | `READ_FILE_MAX_IMAGES_PER_CALL = 8`，超出的图只返回文字说明 + 分批提示（`images_deferred` 计数） | `FlashReadFileTool._invoke_multi` |
| 4 | `on_model_exception` 新增 413 分支：摘图后 `request_retry(0)` 重发一次，**不写** unsafe 黑名单 | `MultimodalImageRail` |
| 5 | `is_request_too_large_error`：只沿 `__cause__` / `cause` 链找 `status_code == 413`，不看错误文本 | `MultimodalImageRail` |

实测效果（同一缩图函数重算，base64 后请求中图片部分）：

| 场景 | 修复前 | 修复后 |
|---|---|---|
| 6 页 PDF，200 DPI 渲染 | 12.9MB | 4.5MB |
| 7 页横版 PDF（`pdf24_已转换 (1).pdf`），200 DPI 渲染 | 20.6MB（超过线上被拒的 16.2MB） | 6.7MB |

6MiB 的取值依据：base64 后约 8MB，低于线上已验证可通过的请求体大小（约 13MB），并留有
余量应对网关上限调整。网关的精确上限未入库（SDK 只保留 `APIStatusError: Error code:
413`），只能确定落在 13MB 与 16.2MB 之间。

### 拒绝的方案

- **只调低 `multimodal_image_budget`，不动单图上限**：预算会把超出的图直接降级成状态行，
  6 页 PDF 这种"每页都要看"的任务会静默少看几页；单图上限收紧后同样的页数不需要牺牲。
- **把 413 接到 `ContextOverflowRecoveryRail` 的 force_compact**：超的是图片字节，文字只占
  请求体的约 0.5%，压缩文字救不了；且该 rail 对 413 是"压缩后重试"，图片仍会重放。
- **修改 agent-core 的 `READ_IMAGE_MAX_BYTES`**：需要跨仓发版；jiuwenswarm 侧用类属性覆盖
  即可生效，且能按 profile 分别取值。
- **按错误文本识别 413**（`error code: 413` / `request entity too large` 等词法）：首版实现
  同时保留了文本兜底，评审时去掉。413 是 HTTP 协议里"请求体过大"的标准语义，状态码已经
  足够；文本兜底只能多覆盖"返回 400 却在文本里写请求体过大"这类未经证实的情形，却会把
  任何恰好带这几个词的错误都当成请求体超限。若某上游确实用 400 表示请求体过大，按该
  上游单独处理。
- **413 分支也写 unsafe 黑名单**：图片内容本身没有问题，只是太多太大；拉黑会让重试后的
  模型无法分批重读同一批图，任务直接失去自救路径。
- **`read_file` 名额设为 10（与文件数上限一致）**：窗口只保留 8 张，第 9、10 张立刻被淘汰，
  等于白读。对齐窗口上限才能保证"读到的都能看到"。

## 回归证据与适用范围

- 候选版本：`dev-stable` 工作区（基于 `df7a3d1eb`），agent-core `D:\agent-core @ 91685c483`。
- 新增测试先红后绿：
  - `test_upload_image_per_image_cap.py`（3 例）：对话上传路径的单图上限与 read_file 路径同值（1 MB）；超限上传图被压到上限内；未超限的原样发送。变异验证：把上传路径改回 10 MB，前两例先红。
  - `test_flash_read_tool_image_budget.py`（8 例）：单图上限低于 agent-core 默认值；1MB 字节
    上限触发转码（用 800×800 噪声图，体积落在 1MB 与 3.6MB 之间、尺寸不超限，并在 3.6MB
    下原样透传作反证）；**真实 `_read_image` 链路读的是 `self.READ_IMAGE_MAX_BYTES`**（走
    agent-core 调用点，而不是把常量显式传进去——把调用点改成模块默认 3.6MB 时只有该用例
    会红，见下条）；单次调用附带图片数受名额约束、其余返回文字说明；名额内不裁剪；
    文本文件不占图片名额；读图名额与窗口缺省相等。
  - `test_multimodal_image_rail_request_too_large.py`（8 例，用 agent-core 真实 `build_error`
    构造包装后的 181001）：外层无 `status_code` 时沿 `__cause__` 识别 413；`status_code` 在
    异常链上也能识别；**错误文本里写 413 但链上无状态码不算**；链上状态码 400 时以状态码
    为准；413 摘图 + 单次重试；不写黑名单；只重试一次（第二次调用前把图片放回窗口、
    并断言 `ctx.extra` 降级标记已置位，确保走到护栏而不是"窗口无图"早退分支）；窗口无图
    时不重试。
  - `test_team_multimodal_image.py` 增 1 例：配置缺项时字节预算与张数预算都回落到出厂默认，而非 0。
  张数与字节是同一类缺陷：窗口张数缺项时也会变成"不限"，而 flash `read_file` 的单次名额是固定
  常量 8，两者会漂移。
  - `test_resource_config.py` 增 1 例：出厂模板的两个预算都非 0，且与代码缺项回落值是同一组数。
- 回归：`tests/unit_tests/agents/harness/common/rails` + `.../common/multimodal` + `tests/unit_tests/agentserver/rails` + 受影响的服务端 / 配置 / swarm 测试共 **785 passed**；以下为各文件的分布：
  `tests/unit_tests/agentserver/rails` 与其余文件合并统计，见上一行。
  `test_stream_utils_error_code.py` / `test_flash_file_guard.py` /
  `test_flash_adapter_tool_face.py` / `test_native_image_tool_wiring.py` /
  `test_resource_config.py` / `test_team_multimodal_image.py` 共 **52 passed**。
- `model_factory._build_multimodal_image_rail` 冒烟：缺项 → 6291456；显式 0 → 0（仍不限）；
  显式 123 → 123。
- **未覆盖**（真实网关不可用）：端到端 413 往返后的自动摘图重试；6MiB 是否对所有网关
  实例都留足余量。重验条件：拿到网关侧精确上限后，用 8 张 1600×900、每张约 2MB 的 PNG
  回放原任务。
- `tests/unit_tests/agentserver/test_flash_edit_tool.py` 有 14 例失败，**与本次无关**：暂存
  本次改动后同样 14 failed / 25 passed，属 flash 编辑工具的既有问题，未在本次处理。

## 防错模式与资料同步

- **"0 = 不限"的配置项不能把 0 同时当缺省回落值**：缺项与显式 0 语义不同，前者应回到
  出厂默认。凡是 `.get(key, 0)` 且 0 表示"不限 / 关闭"的预算类配置，都要经
  `resolve_*` 函数区分 `None` 与 `0`。
- **SDK 包装异常后外层没有 `status_code`，但它并没有丢**：agent-core 用 `from` 保留了原始
  异常，状态码仍在 `__cause__` 上。按状态码分流应沿异常链查找，而不是退而匹配错误
  文本——错误文本是各上游自己的措辞，按文本匹配会误伤别的错误（[[S_07]] N9 目前只看
  外层 `exc.status_code`，包装后的 413 在它那里会静默失效；若改成沿链查找，请求体超限的
  413 又会被它拉去压缩——已登记为遗留）。
- 已同步：[[S_22]] 新增 N12 / N13、数据结构、执行路径 P11、异常分支、修改检查单；
  `jiuwenswarm/agents/harness/AGENTS.md` 术语表增补"请求体预算"。
- 另见服务端同轮修复 `jiuwenswarm/server/docs/bugfix/B_13_chat-error-request-too-large-code.md`
  （`chat.error` 补 `request_too_large` 结构化 code）。

## 遗留与后续

- **`ContextOverflowRecoveryRail` 把所有 413 当上下文溢出**（[[S_07]] N9）：目前因
  `status_code` 丢失而未触发；若 agent-core 日后保留 `status_code`，请求体超限的 413 会
  被它拉去 force_compact，需要在 S_07 区分"上下文溢出"与"请求体超限"两种 413。
- **摘图粒度是整个窗口**：网关不告知具体哪张图超限，只能全部摘除后纯文本重试；重试后
  模型需自行分批重读。更细的"按字节逐张淘汰再重试"留待后续。
- **relay-claw 侧文案映射**：host 需认识 `request_too_large` 才能显示"图片过大，已跳过
  部分图片"，否则仍落到 `unknown` / OA.05000090。
- **出厂模板与存量用户（N12 的覆盖面边界）**：`config.yaml` 的默认值只影响新初始化的
  工作区；已部署用户的副本不会被刷新。**装配点的缺项回落只能覆盖"键缺失"的副本，覆盖
  不了"键存在且为 0"的副本**：出厂模板自原生多模态上线（`9050bcb4e`）起写的是显式的
  `multimodal_image_budget: 0`，而读取配置时的合并
  （`common/config.py` 的 `get_merged_config_dict` → `common/utils.py` 的
  `merge_template_with_override` / `_deep_merge`；企业 provider 路径走
  `fill_template_defaults`）都是"target 显式设置的值不被模板覆盖"的补缺语义——这类
  工作区合并后仍是 0，`resolve_multimodal_image_total_bytes(0)`
  按设计返回 0（不限，[[S_22]] N5），**N12 的字节闸门对它们不生效**。因此在存量部署上
  仍然生效的只有：代码级的两道单图上限（flash `READ_IMAGE_MAX_BYTES`、对话上传
  `_MAX_VISION_INLINE_IMAGE_BYTES`，均为 1MB）与 N13 的 413 摘图重试兜底；**"单次请求
  图片总字节"没有上限**——deep / code 档 `read_file` 读入的图仍可单张到 agent-core 的
  3.6MB，多张一起发仍可能整请求 413，只是会被 N13 接住并摘图重试，而不是发不出去。
  **发布 / 运维指引**：需要 N12 闸门的存量工作区，把 `react.multimodal_image_budget`
  改成 `6291456`（或删除该键，落到缺项回落的出厂默认）；保留 0 即表示该用户确实要不限。
  **本 PR 有意不做配置值迁移**：`0` 在用户侧是合法且被文档化的"不限"语义，配置文件里
  "模板带进来的 0"与"用户自己写的 0"无法区分，静默改写会覆盖用户意图；需要收紧时走
  显式运维动作，不做隐式改配。
