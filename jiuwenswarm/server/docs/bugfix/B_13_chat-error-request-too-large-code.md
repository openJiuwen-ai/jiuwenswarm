# B_13 — 请求体超限（413）的 chat.error 帧无结构化 code：被归类为「休眠 / 网络不稳定」

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-03 |
| 严重程度 | 中（不改变失败本身，但把确定性失败说成网络抖动，诱导用户反复重试同一请求） |
| 范围 | `jiuwenswarm/server/utils/stream_utils.py` |
| 测试基线 | `tests/unit_tests/server/test_stream_utils_error_code.py` 16 passed |
| 关联 spec | 无独立 spec；词法兜底口径与 `jiuwenswarm/agents/harness/docs/specs/S_22_native-multimodal-image-input.md` N13 的 `is_request_too_large_error` 保持一致 |

## 现象

OfficeAce「主持稿撰写」任务（2026-12-01，错误参考号 E-1201-1113-c19e）：`read_file` 读入
8 张 1600×900 PNG，base64 后约 16MB 的模型请求被网关以 413 拒绝。会话 `history.json` 里的
`chat.error` 帧只有 `error` 文本、没有 `code` 字段：

```
[181001] model call failed, reason: openAI API async stream error: APIStatusError: Error code: 413
```

下游 host 只能按 `errorKind=stream_error` 归类，界面显示 OA.05000010「响应中断了，可能
因为电脑休眠或网络不稳定。请稍后重试」。用户据此重试 4 次，每次都原样重放同一批图片，
5/5 全部 413。

## 根因

`build_chat_error_event` 在上游错误 chunk 没有结构化 code 时，只按错误正文做一次
`image_url unsafe` 的词法兜底（`_image_unsafe_error_code`），不认识 413。agent-core 把上游
异常包成 `BaseError(181001)` 后，`status_code` 不再出现在 `chat.error` 帧上，错误文本里
只剩 `Error code: 413`——这是本地唯一可用的指纹，而既有兜底没有覆盖它。

## 决策

在 `_image_unsafe_error_code` 旁新增 `_request_too_large_error_code`，词法为
`error code: 413` / `request entity too large` / `payload too large` / `request too large`
（任一命中），返回 `code="request_too_large"`；`build_chat_error_event` 在结构化 code 缺失时
依次尝试 image unsafe → request too large。优先级不变：显式 `code` / `error_code` /
`finish_reason` 仍先于词法兜底。

server 侧的文本兜底**独立存在**：`chat.error` 帧上没有异常对象、也没有 `status_code`，
错误正文是唯一可用信息，所以这里只能按词法判定。harness 域
`MultimodalImageRail.is_request_too_large_error` 走的是另一条路——只沿 `__cause__` /
`cause` 链找 `status_code == 413`，**明确不看错误文本**（由
`test_is_request_too_large_error_ignores_error_text` 看护）。两侧**不共享词法**：改 server
侧这组 marker 不影响 rail 的判定，改 rail 也不要求同步这里，不要把二者当联动项维护。

## 拒绝的方案

- **在 `chat.error` 帧上透传 `status_code`**：需要 agent-core 在包装异常时保留状态码，
  属跨仓改动；且 host 侧分类器读的是 `code`，新增字段仍要改 host。
- **把 413 归到既有的 `image_url_unsafe`**：语义不同——一个是内容安全，一个是体积超限；
  host 的文案与建议动作都不一样。
- **词法放宽到任意 `Error code: 4xx`**：400 / 429 / 404 各有不同原因，放宽会把参数错误、
  限流也误标成"请求体超限"。

## 验证

`tests/unit_tests/server/test_stream_utils_error_code.py` 新增 3 例：

- `build_chat_error_event({}, <413 文本>)` 得到 `code="request_too_large"`；
- `task_failed` chunk 经 `parse_stream_chunk` 同样带上该 code；
- `Error code: 400` / `429` / 普通报错不被误判。

未覆盖：host（relay-claw）侧对 `request_too_large` 的文案映射，见遗留。

## 已知遗留

- relay-claw 的 `classifyError` 尚未认识 `request_too_large`，在它补上映射之前，界面仍会
  落到 `unknown` / OA.05000090（不再是「休眠 / 网络不稳定」，但也还不是"图片过大"的
  可操作文案）。
- 失败本身的修复在 harness 域：`jiuwenswarm/agents/harness/docs/bugfix/B_16_multimodal-request-body-too-large.md`。
