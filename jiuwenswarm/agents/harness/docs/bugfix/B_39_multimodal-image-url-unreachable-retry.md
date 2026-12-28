# 历史图片临时图床 URL 不可达：模型调用 400 且整轮 0 chunk 失败

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-25 |
| 严重程度 | 高：带历史图片的会话在临时图床 URL 失效后继续对话，每次模型调用 400、整轮无输出；原生多模态长会话均可能触发 |
| 范围 | `jiuwenswarm/agents/harness/common/rails/multimodal_image_rail.py`（`on_model_exception` 新增 URL 不可达降级分支与护栏） |
| 关联 spec | [[S_22]]（新增 N14；S_22 同轮修订至 2026-12-25） |
| 关联问题 | OfficeAce 8778、BUG20261223446947 |
| 关联测试 | `tests/unit_tests/agents/harness/common/rails/test_multimodal_image_rail_image_url_unreachable.py`、`tests/unit_tests/agents/harness/common/rails/test_multimodal_image_rail_image_url_unreachable_core.py` |

## 现象与影响

两例独立现场同根因：

- 8778：会话上下文携带 1 张早先上传的图片，`gateway.log` 14:43:40.693 出现
  `MODEL_HTTP end status=error chunks=0`，`llm.log:5506` 记录同一 400；
  `inject_image_content attached=0 existing=1`。失败 URL 前缀对应 14:41:11 首次
  调用的 span，说明该临时 URL 是早先请求生成后被复用。
- BUG20261223446947：`gateway.log` 15:47:04.943 `status=error chunks=0`，
  `llm.log:245` 同一 400，`inject_image_content attached=0 existing=8`；
  `error.2026-12-23.1.log` 记录 `errorKind=unknown`、`rawError=[181001] model call
  failed`，最终对外为 OA.05000090。失败 URL 前缀对应 15:27:44 首次调用 span。

两例 `history.json` 里图片均为 base64 data URL（`image_url=0`），错误文本均为
`BadRequestError: Error code: 400 - Bad request,InvalidParamException: Failed to get
image content from URL https://…/fg-converter/….png?x-obs-security-token=…, please
check the input url.`。

## 根因与修复决策

因果链：

1. jiuwenswarm 上下文里的历史图片始终是 base64 data URL（`inject_image_content_from_references`
   物化、`_build_multimodal_tool_results_message` 包装）。
2. 模型网关（fg-converter）把图片转存为带安全令牌的临时 OBS URL，文件名带请求
   span；后续请求复用该 URL。
3. 某轮网关拉取该临时 URL 失败，返回 400 `InvalidParamException: Failed to get image
   content from URL`，本次调用 `chunks=0` 直接失败。
4. `MultimodalImageRail.on_model_exception` 原先只识别 413 与图片内容安全措辞，该 400
   不命中、异常上抛；`StreamEventRail` 的 context repair 只修 tool 上下文、不摘图；
   `NotifyingLLMRetryRail` 不重试 400 → 整轮失败。

修复口径：

- `on_model_exception` 新增第三降级分支，谓词 `_is_image_url_unreachable_error`
  匹配网关固定短语 `Failed to get image content from URL`（大小写不敏感）。
- 新增独立护栏键 `_multimodal_image_url_unreachable_stripped`：窗口无图片块时不重试；
  护栏未置位才置位；随后 `strip_image_content_from_messages(messages,
  reason="image url unreachable")` 就地摘图并 `request_retry(0)` 用纯文本窗口重发
  一次。
- **不写** unsafe 黑名单：图片内容没有问题，重试后模型仍可重新 `read_file` 本地原图；
  不改写异常 `.code`；不硬编码网关域名 / URL 形态。

拒绝的方案：

- 「刷新临时 URL」：临时 URL 由网关转存生成，jiuwenswarm 不持有，上下文里只有 base64，
  无法刷新；改由宿主改写网关 URL 属于跨组件越界。
- 并入 unsafe 黑名单：内容安全语义不成立，且会封死重试后的 `read_file` 重读。
- 不摘图直接重试：同一历史图片仍在窗口，网关重放必然再次 400。

## 边界与已知遗留

- 摘图重试后本轮丢失历史图片的视觉信息，模型只能基于纯文本继续或重新 `read_file`
  本地原图。
- 同一次 invoke 内若模型重新 `read_file` 同一张图后再次命中该错误，护栏已置位，
  异常上抛（只降级一次）。
- 终态错误分型（relay-claw `classifyError` / `STREAM_ERROR_SPECS`）不在本仓修改范围；
  该 400 在消费侧仍可能归类为 `unknown` / OA.05000090，错误码与用户文案需另单跟进。
- 临时图床 URL 失效的精确诱因（缓存淘汰 / 对象清理 / 令牌有效期）在网关侧，本仓
  采集日志无法确认。

## 验证

- 先红：新增测试文件因缺少 `_IMAGE_URL_UNREACHABLE_STRIPPED_EXTRA_KEY` 导入失败
  （collection error）。
- 后绿：新增 5 个单测 + 1 个真实 Core 循环集成测试（DeepAgent 首轮收到图片像素并抛
  URL 不可达 400 → rail 摘图重试 → 第二轮模型调用图片块数为 0、历史已写
  `omitted: image url unreachable`、最终输出正常）；全部 multimodal rail 测试文件
  合计 56 passed。
- 命令（工作树，`redirect_editable` shim 指向本工作区并 shadow openjiuwen 快照）：
  `E:/code/jiuwenclaw/.venv/Scripts/python.exe -m pytest
  tests/unit_tests/agents/harness/common/rails/test_multimodal_image_rail_*.py
  -o addopts="--asyncio-mode=auto" -p redirect_editable -q`
