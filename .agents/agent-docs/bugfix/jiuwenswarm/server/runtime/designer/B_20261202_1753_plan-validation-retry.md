---
id: B_20261202_1753_plan-validation-retry
title: 建图最终校验遇到残缺 JSON 后直接结束
type: B
author: "Huang, Zeyu"
author_email: fhfuih@outlook.com
modules:
  - jiuwenswarm/server/runtime/designer
files:
  - jiuwenswarm/server/runtime/designer/model_tools.py
  - jiuwenswarm/server/runtime/designer/orchestration.py
  - tests/unit_tests/design/test_model_tools_core_wire.py
designs: []
design_note: 沿用建图校验与模型调用的既有契约。
---

# 建图最终校验遇到残缺 JSON 后直接结束

导演链已经生成候选图。模型在校验回包的顶层对象闭合前停止，调用层将非空正文交给校验器，解析失败随即中止建图。用户再次发消息会重跑整条导演链。

最终校验现在用同一个候选图和提示词再请求一次。空正文和无法提取非空 JSON 对象的正文共用一次重试额度，连续两次失败由原有错误路径处理。

在模型 SDK 边界模拟空正文与残缺 JSON，验证第二次成功和连续两次失败（含混合顺序），并核对请求消息和次数。模型调用定向测试共 40 项通过。
