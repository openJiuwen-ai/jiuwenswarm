---
id: B_20261224_1416_skill-delivery-metadata
title: 技能包交付前缺少 SKILL.md 元数据校验
type: B
author: zhangmeiliang
author_email: 215575865@qq.com
modules:
  - jiuwenswarm/agents/harness/common/tools
  - jiuwenswarm/server/runtime/skill
files:
  - jiuwenswarm/agents/harness/common/tools/send_file_to_user.py
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - tests/unit_tests/agentserver/test_looks_like_skill_package.py
  - tests/unit_tests/test_send_file_session_dedup.py
designs: []
design_note: 交付前复用既有导入元数据校验，沿用文件卡片和下载令牌协议。
---

# 技能包发送后无法保存

[Issue #8951](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8951) 中，文件卡片提示可保存，导入却报告 `SKILL_INVALID_METADATA`。后缀和 ZIP 目录只能识别候选包。Web 也会按后缀显示保存按钮，单改卡片标记无法避免无效包交付。

在生成下载信息前检查整批待发送文件。按导入端的单文件大小限制读取候选包中的 `SKILL.md`，复用文件头、名称和描述校验。任一包失败时返回文件名及修复提示，整批不发送，允许修复后重试。导入端仍负责完整解包、路径、安装冲突等检查。

## 验证

基于 `release/v0.1.0_enterprise` 的 `8140535b` 同步 [develop PR #13183](https://gitcode.com/openJiuwen/jiuwenswarm/pull/13183)。修复前缺文件头、缺描述、错误 YAML 和缺少清单的包均被报告为发送成功。修复后，企业版模拟对象存储与推送验证失败批次无上传、推送或历史写入，同路径重新打包后可与普通 ZIP 一起发送。另在本地验证修复后使用下载令牌导入成功。回归入口为 `test_looks_like_skill_package.py` 与 `test_send_file_session_dedup.py`。未进行线上模型生成或集群验证。定向回归 403 项通过，11 项 Windows 专用测试跳过。

## 交付预检复查

在 ZIP 目录声明值检查后，预检最多读取单文件上限加 1 字节，按实际读取长度判断是否超限，再解码和解析。压缩数据损坏或意外结束时沿用带文件名的修复提示。

以 `f98c2ffc` 为复查基线，新增测试在修改前有 3 项失败。修复后验证了恰好达到上限的 UTF-8 清单、模拟流多返回 1 字节以及解压异常。定向回归 406 项通过，11 项 Windows 专用测试跳过。本地将导入结果送入网关 HTTP 路由，无效包返回 400，修复后同路径重发并导入返回 200。
