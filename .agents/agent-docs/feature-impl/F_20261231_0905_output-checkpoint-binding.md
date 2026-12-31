---
id: F_20261231_0905_output-checkpoint-binding
type: F
title: 输出检查订阅授权和模型复核的实现与验证
author: CodehubTTG
author_email: tangtiangu@huawei.com
modules: [extension-runtime]
files:
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/extensions_v2/handler_ops/model.py
  - jiuwenswarm/extensions_v2/model_invocation.py
  - jiuwenswarm/extensions_v2/output_checkpoint.py
  - tests/unit_tests/extensions_v2/test_checkpoint_binding.py
  - tests/unit_tests/extensions_v2/test_ras_end_to_end.py
designs: [D-20261231-0905-output-checkpoint-binding]
---

# 输出检查订阅授权和模型复核的实现与验证

[对应设计](../designs/active/D_20261231_0905_output-checkpoint-binding/design.md)

## 配置

部署含 model.output.checkpoint 的 Core 后，使用 JIUWEN_OUTPUT_CHECKPOINT_PACKAGES 和 JIUWEN_OUTPUT_CHECKPOINT_SESSIONS 控制授权，任一为空即关闭。参数在总线构造时读取。默认并发 2，扫描 250 ms，后台 30 s，收尾 3 s，每通道 256 KiB。实际放量前按模型压测。停用包会撤销任务并释放仍有效的主请求。

## 验证

tests/unit_tests/extensions_v2/test_checkpoint_binding.py 覆盖声明校验与授权。设置 JIUWEN_RAS_TEST_PACKAGE 为解压目录后运行 test_ras_end_to_end.py。使用真实 Runtime 和 ReActAgent，测试传输替身覆盖独立模型请求、补发、取消、超时和恢复上限。
