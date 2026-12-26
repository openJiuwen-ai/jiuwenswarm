---
id: B_20261130_1156_design-mode-user-reference
title: 设计模式下的用户参考图问题记录
type: B
author: "Huang, Zeyu"
author_email: fhfuih@outlook.com
modules: [jiuwenswarm/server/runtime/designer]
files:
  - jiuwenswarm/server/runtime/designer/user_references.py
  - jiuwenswarm/server/runtime/designer/script_analysis.py
  - jiuwenswarm/server/runtime/designer/pipeline/reference_led.py
  - jiuwenswarm/server/runtime/designer/smart_graph.py
  - jiuwenswarm/server/runtime/designer/orchestration.py
  - jiuwenswarm/server/runtime/designer/handlers/clip.py
  - jiuwenswarm/server/runtime/designer/handlers/image_nodes.py
  - tests/unit_tests/design/test_user_references.py
  - tests/unit_tests/design/test_reference_led_scenarios.py
  - tests/unit_tests/design/test_clip_reference_binding.py
designs: []
design_note: 按接手讨论沿用统一工作流，修复新建项目的参考图绑定、无人镜头、首帧及拒图错误处理。
---

# 设计模式下的用户参考图问题记录

报障样例是多人角色参考图。另用无人商品、风景和“让这张图片动起来”的用例检验统一工作流。

[问题 5468](https://gitcode.com/openJiuwen/jiuwenswarm/issues/5468) 的用户希望用同一张图片中的两个人物建模。旧版轨迹显示生成了两张单人卡，但缺少后端最终收到的图片记录。接手分支 d2244cd3f1 已将上传图加入视频镜头参考槽；此前的分类输出和接线逻辑仍然每张图片只记录一个角色 ID。

本次修复保留会话模型选择，扩展参考槽的人物匹配记录，按角色 ID 连接上传图片并向生图模型传递各自的辨识线索。角色 agent 每次运行只允许调用生图工具一次，工具参数也无法修改图片编码。本次删除服务端拒图后去掉图片重试的路径，保留原始错误。

角色绑定用例以双人图与三张角色卡重建工作流，截取图片后端调用，核对两份请求的原图数据和对应线索，并断言第三份请求没有收到图片。另以三种拒图错误核对调用次数和错误内容。模型输出由测试替身提供，真实模型对婚礼样例的辨识与生成质量仍需验证。

合并入口后，建工作流和 Director 重建时仍要求角色或独立场景，视频请求也会把开场原图当作普通参考，或给无关镜头附上其他角色的原图。现在两处都允许已分类图片承载无人镜头和完整环境；镜头按出镜角色选择人物参考图。用户明确要求动画化原图时，首镜头单独发送上传原图作首帧。旧专用工作流构建器及其私有工具已移除，保存过的视频节点仍能读取原有调用参数。

回归用例经过 Director 重建、校验和镜头执行，截取视频生成请求，核对有无场景卡时的商品图、直接提供环境的风景图，以及首帧和普通参考图的不同传法。另覆盖同图多人、无关角色、画外角色和后续镜头。各用例使用模型替身；实际生成质量以及改画风、先重绘再动画化等组合用途尚未实测。
