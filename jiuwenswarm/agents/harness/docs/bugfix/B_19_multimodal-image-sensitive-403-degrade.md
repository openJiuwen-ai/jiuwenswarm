# B_19 — 图片内容安全审核 403 未命中降级路径，整轮任务失败

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_19 / multimodal-image-sensitive-403-degrade |
| 关联模块 | `jiuwenswarm/agents/harness/common/rails/multimodal_image_rail.py`、`.../common/multimodal/image_reference.py` |
| 修复日期 | 2026-12-10 |
| 关联 spec | [[S_22]]（N11 扩展图片审核识别词并允许跨行；N5 read_file 路径说明行同时认两种文案、配对跳过元信息行） |
| 关联测试 | `tests/unit_tests/agents/harness/common/rails/test_multimodal_image_rail_image_unsafe.py`、`tests/unit_tests/agents/harness/common/multimodal/test_image_reference.py`、`tests/unit_tests/agents/harness/common/multimodal/test_manifest_mention_injection.py` |

## 复现场景

会话上下文里保留了多张历史 `read_file` 图片（政务网站验证码截图），模型调用窗口为 8 张图。
上游图片内容安全审核返回：

```text
[181001] model call failed, reason: openAI API async stream error:
PermissionDeniedError: Error code: 403 - Input image may contain sensitive information.
```

失败后网关日志只记录 `[StreamEventRail] Attempting context repair` 与
`[MultimodalImageRail] after_model_call final_window_images=8`，没有
`image content rejected by upstream safety review; stripped ...` 降级记录；错误帧最终以
`errorKind=sensitive_input` 上报，整轮任务结束。

## 根因

两处缺口叠加，导致既有 N11 降级路径无法接管：

1. **识别词只覆盖一种上游措辞**：`_is_image_unsafe_error` 要求异常文本同时包含
   `image_url` 与 `unsafe`（AgentArts 400 的措辞）。MaaS 的
   `403 Input image may contain sensitive information` 两个词都没有，
   `on_model_exception` 直接返回，不建立黑名单、不摘图、不重试。
2. **read_file 路径说明行只识别一种文案**：`_READ_FILE_IMAGE_TEXT_RE` 只认
   `Image loaded from read_file: <path>`，而 read_file 工具结果正文使用
   `Image file read: <path>`。历史里两种形态都存在（桥接消息用旧文案、工具结果正文用
   新文案，存量会话还可能来自更早的写入通道），只认一种会让按说明行配对路径的消费方
   漏图——黑名单取不到路径、预算卸载后的图无法判定为已处理。

## 修复口径

- `multimodal_image_rail.py`：把识别词改为模式表，同时覆盖
  `image_url.*unsafe` 与 `input image.*sensitive information`；正则开 `DOTALL`，
  错误文本跨行时仍命中；只匹配「图片 + 审核」组合，裸 403 / 鉴权 403 不命中。
- `image_reference.py`：路径说明行同时识别
  `Image loaded from read_file:` 与 `Image file read:` 两种前缀；
  路径末尾停止条件兼容真实换行与字面量 `\n` 元信息，且只在已知元信息前缀前截断，
  避免误伤路径中恰好含 `\n` 的目录；「说明行 + omitted 占位」相邻配对跳过
  `format:` / `size_bytes:` / `Image bytes ...` 元信息行，真实 read_file 输出
  （说明行与元信息同块）不会打断配对。

修复后，该 403 与 AgentArts 400 走同一条路径：记录本轮已发出图片路径 →
摘除历史图片块并写 `omitted: unsafe` → 纯文本窗口重试一次；read_file 护栏
按黑名单拒绝同一张图的重复读取。

## 测试

- `test_on_model_exception_recognizes_maas_image_sensitive_403`：MaaS 403 触发
  摘图、单次重试，且黑名单包含 `Image file read:` 形态的 read_file 路径。
- `test_on_model_exception_recognizes_multiline_agentarts_error`：错误文本跨行时
  仍命中并降级，防止识别词收窄后漏掉原有 AgentArts 措辞。
- `test_on_model_exception_blacklists_real_newline_read_file_path`：真实 read_file
  输出（真换行 + 多行元信息）也能取到黑名单路径。
- `test_on_model_exception_ignores_plain_403`：普通鉴权 403 不摘图、不重试。
- `test_read_file_source_line_accepts_legacy_and_current_wording`：两种说明行
  都能解析出干净路径，字面量 `\n` 元信息不会混入路径。
- `test_stripped_read_file_image_with_metadata_is_not_referenced_again`：说明行与
  元信息同块时，摘图后的路径仍判定为已处理，清单门不再补引用行。

## 风险与后续

- 上游不返回具体违规图片，降级仍会摘除本轮全部图片；这是 N11 的既有语义。
- 历史工具图片跨轮长期保留会持续放大审核误判面；是否按轮清理属产品策略，
  不在本修复范围。
- 宿主侧对图片审核错误的用户文案由 relay-claw 负责，本修复只保证任务可继续。
