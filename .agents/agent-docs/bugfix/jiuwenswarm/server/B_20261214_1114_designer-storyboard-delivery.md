---
id: B_20261214_1114_designer-storyboard-delivery
title: Designer preserves authored shot state through review and delivery
type: B
author: BarakeelFanseuKamhoua
author_email: padacobarak@gmail.com
modules:
  - jiuwenswarm/server/runtime/designer
  - jiuwenswarm/server/runtime/design
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/runtime/designer/orchestration.py
  - jiuwenswarm/server/runtime/designer/pipeline/storyboard_clip_state.py
  - jiuwenswarm/server/runtime/designer/pipeline/scene_scope.py
  - jiuwenswarm/server/runtime/designer/pipeline/source_requirements.py
  - jiuwenswarm/server/runtime/designer/handlers/compose.py
  - tests/unit_tests/design/test_storyboard_delivery_integrity.py
designs: []
design_note: Corrects data loss and delivery defects within the existing independent-shot workflow.
---

# Designer storyboard delivery

## Failure and decision

In four projects, the initial analysis omitted the source array. A prose-only storyboard review discarded the authored timed actions in eight final rows. The archive plate inherited another room's furniture. The gallery plate placed a second watch on the table. Silent clips triggered a synthetic score during composition.

Keep the authored row if a proposed replacement omits required states. Bind shot exceptions by cast ID before packing. Derive each environment from its own scene ID and keep portable inventory separate. Use only approved storyboard facts to prepare a shot. Generated clips feed composition only.

## Evidence and limits

The offline regression file covers partial review responses, hand transfers, flashbacks, room isolation, packed reference bindings, audio timestamps and retry state. The frontend test covers the distinction between privacy moderation and generic rejection. Rendering remains unverified. The change adds no provider requests.

## 复现与修复

四个项目的初始分析均未输出来源约束数组。分镜文字审校导致八个镜头丢失时序状态。档案室引用了阅读室的家具，画廊底图提前出现随身怀表，无音轨视频在合成时被加上配乐。

审校返回的结构化信息不完整时保留原分镜。按角色标识绑定单镜服装例外，按场景标识隔离固定陈设。手持道具的归属与手别来自分镜。各镜头独立生成，成片按实际媒体信息报告。

## 验证范围

离线单元测试覆盖状态保留、跨场景道具、参考图拼接、静音和音频时间戳、重试错误及隐私提示。未调用模型生成新素材，画面执行效果仍需单独验证。

## Follow-up on 2026-12-14

The subsequent four-film run exposed three input defects. A release left stale hand assignments, a recurring seat crossed an intervening room, and video requests omitted the physical descriptions behind prop IDs.

The storyboard now records the resting holder and location on deposit. Compilation clears the individual grip while preserving unrelated props. For older boards, explicit destinations and matching placement clauses can disambiguate stale grips. An empty hand map alone does not prove release. Scene and visible cast scope apply to blocking and wardrobe. Partial cast keep their exceptions. The clip packet and video prompt receive the relevant inventory, including counts and cited physical details. These steps require no rendered input or additional model call.

The regression cases are in `tests/unit_tests/design/test_shot_prop_delivery.py`. Offline reconstruction used the four saved graphs and their ordered reference manifests. It checked all 11 shot packets and prompts for the reported defects. It did not generate new video or verify how a provider renders the instructions.

## 2026-12-14 后续修复

四部影片暴露出道具放下后手别残留、跨场景座位约束泄漏及道具外观描述缺失。分镜记录放置位置和实际持有者，只清除已放下道具的手别。旧数据可结合明确的位置和放置动作消除冲突，不能仅凭空手别映射判断已经放下。按场景和出镜角色筛选站位及服装，保留局部出镜角色的单镜服装。镜头任务和视频请求均使用本镜道具的数量及外观。离线重建四个存档项目的 11 个镜头任务和请求文本，未调用生成服务，未验证实际画面。

## Handoff geometry and prop state on 2026-12-14

The next four saved projects exposed a mismatch between an empty room layout and a timed exchange. A doorway could be several steps from a stationary recipient. A single beat could also record both receipt and placement, leaving a grip on an object already resting on a surface.

The existing planning calls now request received_by and contact_at on handoff beats. The room sheet gets only the fixed geometry for its own setting. The shot packet and submission describe the participants, shared contact and sequence. The compiled storyboard keeps an intermediate receipt separate from the resting holder. Older boards use unambiguous owner changes with evidence of direct contact. Ambiguous grips are left unspecified. Fixed furniture survives mixed inventories, and a general costume consistency instruction no longer overrides a garment.

Offline tests in tests/unit_tests/design/test_handoff_staging.py cover moving and seated participants, reversed exchanges, indirect transfers, missing owner deltas, explicit edits and repeated compilation. Reconstruction checked the saved shot and room inputs without regenerating media. These checks cannot establish physical correctness in generated frames.

## 2026-12-14 交接空间与道具状态

后续四个项目显示，空场景的门洞可能离固定座位太远。同一节拍内先接过再放下物品，也可能留下错误的手持状态。

现有分镜规划记录接收者和交接位置。场景图只使用本场景的固定布局，镜头任务和视频请求明确交接双方、接触点及松手顺序。接收记录与最终持有者分开。旧分镜只在有明确交接动作和唯一持有者变化时推断，手别不明确时不猜测。过滤可移动物品时保留相邻固定陈设，整体服装一致性不作为换装指令。

离线测试覆盖固定座位、走动、反向交接、间接传递、缺失持有者、用户编辑及重复编译。用存档重建场景和镜头输入，未生成新素材，不能据此确认实际画面效果。
