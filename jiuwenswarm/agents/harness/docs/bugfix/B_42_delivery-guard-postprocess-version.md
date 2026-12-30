# Deep 回合末比对把发送后的加标版本误判为「已更新版本、未重新发送」

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_42 / delivery-guard-postprocess-version |
| 关联模块 | `jiuwenswarm/agents/harness/common/rails/deep_artifact_delivery_rail.py`（`ArtifactDeliveryGuardRail`）、`artifact_delivery.py`（`partition_by_receipt`） |
| 归档日期 | 2026-12-29 |
| 测试基线 | `test_deep_artifact_delivery_guard.py` + `test_model_timeout_delivery.py` + `test_turn_stall_guard.py` + `test_send_file_session_dedup.py` + `test_flash_artifact_delivery_guard.py` + `test_flash_artifact_post_process.py` + `test_flash_todo_close_nudge.py` + `test_turn_finalizer_stub_matrix.py` 318 passed |

## 现象与影响

Deep 会话里模型生成 `squares_1_to_100.py` 并调用 `send_file_to_user`，文件已送达。回合结束时界面却弹出
「以下文件已生成，但尚未发送给你：…（已更新版本、未重新发送）」。用户已经拿到文件，提示与事实不符。

## 根因

`send_file_to_user` 送达后，`image_watermark` 扩展给 `.py` 文件头部加了 `# AI生成` 注释，磁盘上的文件
被改写（日志里 `Prepended code comment to` 出现在推送成功后约 0.03 秒）。回合末比对只看
「当前版本指纹 == 发送回执指纹」，不相等就归为「先发后改」。

Flash 在 [[B_36]] 之后已经在 `_post_process_artifacts` 里记下「发送版本 → 后处理版本」，回合末比对
据此放行；但这段逻辑只写在 `FlashTurnGuardRail`，公共守卫 `ArtifactDeliveryGuardRail` 没有，
Deep 走的是公共守卫的比对，因此误报。

## 修复

把后处理版本的记录下沉到公共守卫，Flash 与 Deep 共用一份实现：

- `DeliveryState` 新增 `request_id` 与 `postprocess_versions`，以及 `matches_delivery`（均在
  `ArtifactDeliveryGuardRail` 中定义，原为 Flash 私有）。
- `ArtifactDeliveryGuardRail._post_process_artifacts`：`send_file_to_user` 调用后，只对本次真实送达
  （`confirmed_delivery_versions` 有回执）且磁盘版本仍等于回执的文件执行后处理；执行后版本有变化的
  路径记入 `postprocess_versions`，并经 `remember_postprocessed_versions` 写入会话台账供跨请求去重。
  其余工具仍走 `ArtifactPostProcessRail` 原路径。
- `partition_by_receipt` 新增 `postprocess` 参数：当前版本等于已登记的后处理版本时不归入「已更新版本」。
- `FlashTurnGuardRail` 删除自己的 `_post_process_artifacts`，只保留 `_forget_postprocessed_edits`
  （后处理前清除该路径的改稿登记，供 Flash 的改稿提醒使用）。

发送回执本身不改写：后处理结果不登记为另一次发送。

### Deep 的行为变化

- 发送后的后处理 hook 只对本次真实送达且版本仍等于回执的文件触发。
- 合成提醒（`artifact-delivery-nudge-` 前缀、不执行真实发送）路径下不再触发后处理 hook。此前这条
  路径会对尚未发送的文件加标，下一轮得到一个未登记的版本。

## 不在本次范围

- Flash 主模型无视 `[FILE_DELIVERY_CHECK]` 提醒时没有提示，是既有缺口，未改动。
- 没有做实机验证；修复前后的对照只有单测与当时的日志时间线。

## 关联

- [[S_30]]：交付守卫的公共回执约定、先发后改与后处理版本。
- [[B_36]]：Flash 文件交付提醒，后处理版本的首次引入。
- [[B_17]]：产物后处理读取状态同步。
