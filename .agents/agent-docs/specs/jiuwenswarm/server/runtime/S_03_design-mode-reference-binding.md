---
id: S_03_design-mode-reference-binding
title: 设计模式下的参考图绑定
type: S
author: "Huang, Zeyu"
author_email: fhfuih@outlook.com
modules: [jiuwenswarm/server/runtime/designer]
files:
  - jiuwenswarm/server/runtime/designer/user_references.py
  - jiuwenswarm/server/runtime/designer/handlers/image_nodes.py
  - jiuwenswarm/server/runtime/designer/pipeline/reference_led.py
  - jiuwenswarm/server/runtime/designer/smart_graph.py
  - jiuwenswarm/server/runtime/designer/orchestration.py
  - jiuwenswarm/server/runtime/designer/handlers/clip.py
  - jiuwenswarm/server/runtime/designer/pipeline/reference_allocation.py
---

# 设计模式下的参考图绑定

主要使用场景是角色参考；另有无人商品、风景和动画首帧的请求级回归测试。改画风和先重绘再动画化等组合用途尚未实测。

新建视频工作流时，每份人物图片占一个参考槽。分类结果的 `character_matches` 将图中已识别的剧本角色 ID 映射到可选的图内辨识线索，例如位置或发饰。空字符串表示已知对应人物、没有额外线索。已有的单值 `character_id` 结果仍按原规则匹配。

角色卡声明的 ID 与该图片记录中的角色 ID 有交集时，工作流将同一个上传节点连到该卡，并在重建工作流时保留这一对应关系。角色卡的生图请求按实际收到的图片顺序标注参考槽；每个槽只给出与本卡人物对应的辨识线索。生图服务拒绝带图请求后，节点报告错误，由用户决定是否重新生成。

镜头自动收集已匹配的人物参考图时，图中至少一个绑定角色须在该镜头出镜。与镜头没有共同出镜角色的合影不会被自动附加。工作流显式连入镜头的图片仍按该连线传递。

已分类的上传图可以单独承载无人出镜的镜头。上传图提供完整环境时，可以省略独立场景卡；如果剧本声明了独立场景，镜头仍引用对应场景卡。

用户明确要求“让这张图片动起来”且分类结果为 `animate_image` 时，第一个镜头将原图单独作为首帧传入。首选标为 `motion_source` 的图片，缺少该标记时使用第一张非纯风格图。后续镜头按各自参考图生成。普通展示商品或讲故事使用 `multi_ref_story`，上传图作为参考图传入。

镜头提交前，以实际模型、适配器和生成模式确定容量，再扣除场景卡及其他必需素材占用的槽位。人物卡全部放得下时，按最终绑图顺序使用原卡。在启用实验性拼图的标准托管 H3 路线上，剩余 K 个人物槽不足时，前 K−1 张原卡仍单独传入，第 K 个人物与随后人物按原顺序共用一张拼图。每格记录角色、原图摘要和像素范围。画面走位独立于拼图位置。其他路线、无剩余槽或拼图不可辨识时，报告具体不足；不静默删除人物。后续单人镜头仍使用该人物原卡。

接收方编号按最终素材顺序生成。请求快照保留可重放的本地输入，重生成使用当前项目。成片可播放、素材提交成功、视觉要求经渲染验证分别记录；未配置校验模型的要求标为未验证。
