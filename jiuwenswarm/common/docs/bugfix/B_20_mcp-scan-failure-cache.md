# MCP 扫描失败漏记与负缓存覆盖健康记录

2026-12-31 · 关联 [S_09 MCP 集成](../specs/S_09_mcp-integration.md)

## 现象与根因

扫描失败有四类入口（首次 add、update_servers、rescan_servers、周期 scan_once），但失败落账不统一：
首次 add 与周期扫描在缓存无记录时直接丢弃失败；rescan / update 失败虽保留 tools/version，却缺少
统一状态字段；`list_servers` 不回显 `last_error`，也没有只读状态接口。结果是一个不可用服务在
`list_servers` / `get_server` 里看起来与健康服务无异，只有 `scan_fail_count` 阈值日志才偶尔暴露。

另外失败落账原来在 `await _discover(...)` 之后锁外无条件执行：并发 update 成功后再落旧失败会把
健康记录改成失败，服务先被删除再失败会留下幽灵负缓存；并发同名 add 一成功一失败时，失败也可能覆盖
刚登记的健康记录。

## 决策

四类扫描失败统一经 `_record_scan_failure_locked` 落账（持 `self._lock`）：

- 已有记录仅更新 `last_scan_at / last_scan_ok / last_error / scan_fail_count`，保留
  `tools / version / connect_params`；
- 无记录时建立负缓存（`tools=[]`、`version=0`、`connect_params={}`、`scan_fail_count=1`），
  不写入 `_registry`，不出现在 `list_servers`；
- update 失败落账前复核 `registry.get(name)` 仍存在、配置指纹未变且无 owner 冲突；add 失败落账前
  复核同名名称尚未被并发 add 登记。与成功路径的并发校验对称；
- `remove_servers` 清理从未登记成功的负缓存并返回 `ok: true`（再次删除为 not found）；
- `snapshot_for_chat` 把 `connect_params` 为空的记录按 Unknown 处理，避免负缓存被当作可用服务；
- `list_servers` 回显 `last_error`；新增只读 `list_cached_statuses()` / `get_cached_status(name)`，
  返回 `tools_count / version / last_scan_at / last_scan_ok / last_error`。

## 拒绝的方案

- 在 `_cache` 之外单独维护失败表：需要两份状态同步，且 `snapshot_for_chat`、`remove_servers` 仍要
  额外分支；
- 失败时清空已有缓存：会让已可用服务因一次瞬态抖动立即不可用，也破坏 `rescan` 失败保留 tools/version
  的既有契约；
- 只记日志不落状态：`list_servers` / `get_server` 仍无法区分扫描失败与健康服务。

## 验证

- `tests/unit_tests/agentserver/test_mcp_server_registry.py`：
  - `test_add_scan_failure_records_negative_cache`、`test_periodic_scan_failure_creates_record_without_cache`
    断言负缓存建立、不进 `list_servers`、`snapshot_for_chat` 排除；
  - `test_rescan_failure_keeps_tools_and_marks_status`、`test_update_scan_fail_keeps_old` 断言失败后
    `last_scan_ok is False`、`last_error` 非空、`scan_fail_count == 1` 且 tools/version 保留；
  - `test_scan_failure_then_success_resets_status` 断言成功扫描清零失败状态；
  - `test_periodic_scan_failures_increment_and_log_threshold` 断言连续失败自增及阈值 error 日志；
  - `test_remove_clears_negative_cache` 断言语义删除清理负缓存、再次删除为 not found；
  - `test_concurrent_add_failure_does_not_override_healthy_record`、
    `test_update_failure_does_not_recreate_removed_record` 断言并发与删除竞态下不覆盖健康记录、
    不产生幽灵记录。
- 本地回归：`pytest tests/unit_tests/agentserver/test_mcp_server_registry.py` → 66 passed。
