---
id: B_20261207_1053_history-extra-timestamp-units
title: history extra 中毫秒级流时钟覆盖秒级 timestamp 造成时间单位混用
type: B
author: openjiuwen_ai
author_email: openjiuwen_ai@163.com
modules:
  - jiuwenswarm
files:
  - jiuwenswarm/server/runtime/session/session_history.py
  - tests/unit_tests/server/test_beta3_extension_merge_compatibility.py
designs: []
design_note: prepare_history_record 合并路径上的单点局部缺陷修复，无独立设计文档。
---

# history extra 毫秒流时钟覆盖秒级 timestamp 修复记录

## 现象与影响

历史记录持久化后，`history.jsonl` 中部分记录的顶层 `timestamp` 字段从秒级变为毫秒级。实测一个受影响会话中共 116 条 `chat.tool_call` / `chat.tool_result` 事件记录混入毫秒值。按 `timestamp` 排序回放、截断或做时间差计算的消费者会把毫秒值当作秒级时间戳，导致这些记录被排到几十年后或被时间窗口过滤掉，表现为：

- 历史恢复后工具调用结果丢失或顺序错乱；
- 基于时间差的历史截断逻辑误判，可能保留过期记录或丢弃新记录。

## 根因

live 通道的 `chat.*` 载荷（自 2ce28c07 起）在 `extra` 中携带 `timestamp` 字段，取自流时钟（毫秒）。`prepare_history_record()` 收到后通过 `item.update(serialized_extra)` 盲目合并到记录顶层，毫秒值覆盖了已有的秒级 `timestamp`，同一条记录内出现单位混用。

## 修复决策

在 `prepare_history_record()` 中、`item.update(serialized_extra)` 之前对 `extra` 中的 `timestamp` 做**条件剥离**：仅当值为数值型毫秒（`isinstance(v, (int, float)) and not isinstance(v, bool) and v > 1e11`）时 `pop` 丢弃，其余类型原样透传：

- 阈值依据：秒级时间戳约 `1.7e9`，毫秒级约 `1.7e12`；以 `1e11` 为界可将毫秒/微秒/纳秒级数值全部覆盖，且不影响秒级数值；
- ISO-8601 字符串例外：extensions_v2 平台契约允许 str 型 ISO-8601 `timestamp` 覆盖记录时间戳（`test_platform_display_timestamp_and_json_object_keys_remain_compatible` 锁定该行为），必须透传不可剥除；
- `_serialize_value_with_flag()` 对 dict 逐键重建副本，`pop` 不会变异调用方传入的 `extra`；
- 存量已落库的混单位记录不做迁移，由使用方按需另行处理。

## 回归证据与适用范围

```text
PYTHONPATH=<openjiuwen checkout> python -m pytest \
  tests/unit_tests/server/test_beta3_extension_merge_compatibility.py -o addopts=""
22 passed
```

新增 3 个用例：

- `test_prepare_history_record_drops_millisecond_extra_timestamp`：`extra={'timestamp': 1733568000000.0, 'completed_at': 1733568001.0}`，断言合并后记录顶层 `timestamp == 1733568000.0`（秒级保留），`completed_at` 正常合并，且调用方 `extra` 字典未被变异。该用例在修复前稳定失败（毫秒值覆盖秒级）。
- `test_prepare_history_record_keeps_plain_extra_fields`：不含 `timestamp` 键的 `extra` 正常合并，确认剥除逻辑不误伤其他字段。
- `test_prepare_history_record_keeps_iso_string_extra_timestamp`：`extra={'timestamp': '2026-10-27T10:00:00Z'}` 断言 ISO-8601 字符串透传并覆盖记录时间戳；红绿对照实锤旧版无条件 pop 会把它丢掉（`assert 123.0 == '2026-10-27T10:00:00Z'` 失败），收窄后通过。

覆盖范围：仅验证 `prepare_history_record` 合并语义，未在完整 live 会话回放链路中联调验证。
