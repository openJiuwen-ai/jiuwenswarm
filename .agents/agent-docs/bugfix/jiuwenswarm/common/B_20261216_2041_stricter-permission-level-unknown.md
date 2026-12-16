---
id: B_20261216_2041_stricter-permission-level-unknown
title: stricter_permission_level 对未知权限级别返回原始字符串
type: B
author: xiaozou-second
author_email: 299442423+xiaozou-second@users.noreply.github.com
modules:
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/permission_tools.py
  - tests/unit_tests/common/test_permission_tools.py
designs: []
design_note: 修正既有公共函数的返回值值域，不改变权限等级顺序与调用方契约，无独立设计。
---

# stricter_permission_level 未知权限级别归一化修复记录

## 现象与影响

`stricter_permission_level()` 的 docstring 声明未知输入按 `ask` 处理，但实现只在 rank 比较时用 `PERMISSION_LEVEL_RANK["ask"]` 兜底，返回值仍是调用方传入的原始字符串。输入拼写错误或外部来源的未知级别（如 `sometimes`、`bogus`）会原样穿透，下游 `PermissionLevel(level)` 枚举构造抛出 `ValueError`，中断权限检查链路（如 team smart permission rail）。

## 关联设计与当前契约

无独立设计。当前契约是 `stricter_permission_level()` 返回值恒属于 `{allow, ask, deny}` 封闭值域，未知输入归一化为 `ask`，与 `auto_config` 中 `_normalize_level` 的口径一致。

## 根因与修复决策

旧实现先取 rank 再直接返回 `left_level` / `right_level`，把"比较按 ask 排序"误当成"返回按 ask 归一化"。修复改为先检查是否在 `PERMISSION_LEVEL_RANK` 中，不在则将对应输入归一化为 `"ask"`，再做 rank 比较并返回归一化后的值。

未引入新默认值或放宽比较语义；调用方入参已归一化的路径（`auto_config`）行为不变，仅收窄未知输入的返回值。

## 回归证据与适用范围

- 新增 `tests/unit_tests/common/test_permission_tools.py`，参数化覆盖未知/大写/混合输入 5 组用例。
- 红绿证据：基线（HEAD^）上 5 用例 2 失败（`('sometimes','allow')` 返回 `sometimes`、`('allow','bogus')` 返回 `bogus`）；修复后 5/5 通过。
- 未验证范围：依赖真实外部配置来源的端到端权限链路未单测，由既有调用方测试覆盖。若改动 `PERMISSION_LEVEL_RANK` 或调用方对返回值的假设，需重跑该回归。

## 防错模式与资料同步

"默认值兜底"同时覆盖比较与返回值两处，避免仅兜底排序导致非法值穿透。本次未新增 spec 变更。

## 遗留与后续

无。
