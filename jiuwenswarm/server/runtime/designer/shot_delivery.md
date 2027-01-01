# Designer shot delivery

## Authoring and editing

Designer uses the user request, source facts and reference classifications to write a brief and a structured storyboard. Each document has one authoring stage. Graph construction does not ask a model for a second plan, a score or a rewrite. The execution backend publishes the authored documents through the brief and storyboard handlers. A user-requested edit can initiate new authoring.

The production Bible comes from the final shot list. The canvas table presents those shots. Loading a structured project does not turn table text back into shot data. Older canvases and explicit storyboard edits can import a table. Keep typed state such as hands, prop ownership, positions, wardrobe exceptions and speaker IDs in the structured rows.

### What the storyboard must supply

The authoring calls return a cast ID for each person or group, a physical location ID for each set, and shot-local facts. The original request supplies the quoted evidence. A missing or invalid citation cannot create a new requirement. A character card can use a baseline garment even if that garment has a bounded range in the story. Record outfit changes with their own scope and slot.

- Keep the visible cast separate from the ordered reference set. Use `reference_exclusion` for prohibited cards. An absent selection keeps the normal visible cast and partial appearances eligible for references.
- Use `visible_parts` and `excluded_parts` for partial appearances. Include `visible_slots` to identify exposed clothing, or an empty list for no visible garments. Keep layers in separate slots.
- Use `physical_id`, `fixed_features` and `anchors` for the room. Reference a mark by `anchor_id` on the character. Keep transient states on the relevant shot.
- Use `received_by` for a transfer and `released_to` for a deposit. Keep held objects and anatomical hands keyed by object ID. Separate timelines with `story_thread`.

Saved projects with prose alone may lack these fields. Check the structured rows when importing them. The runtime does not attempt to infer a new cast selection, garment change or completed deposit from arbitrary wording. An incorrect authoring decision can still reach the renderer.

## Independent shots

Each shot uses its own opening state, timed beats, closing state and camera position. Shared setting plates establish room geometry. A handoff specifies the contact point, who holds the object at each beat and where it comes to rest. Camera changes affect screen direction without moving the room. A repeated line remains valid when the storyboard assigns it twice.

A generated clip cannot supply another shot with media, prompts, dialogue or scheduling prerequisites. Use an independent upload for motion. Connect finished shots to the composer and arrange playback there. A missing required shot blocks composition. Selecting a historical take reuses its saved media. Technical checks on playable files and timing do not establish that a model rendered the intended content.

## Cast and reference limits

A voice alone does not require a visible person. A visible sleeve normally requires the character sheet even when the speaker is outside the frame. If the user specifies an exclusive set of sheets, respect that selection and carry the visible part and its shot-specific clothing through the shot prompt. Reconcile required cards and edges before scheduling.

Designer reserves the room and other standalone references first. On routes that allow shared images, overflow fills the last eligible cast slot first, then earlier slots, with at most four panels per image. The prompt and manifest use the submitted image order and panel locations. Native Wan 2.6 and 2.7 reference-to-video require separate subject images. If the selected route cannot represent every required input, stop before submission and report the constraint.

Model limits are in `pipeline/video_limits.py`. Designer applies them through `media_generation.py`, `video_submission.py` and `video_omni.py`. The shared generation tools retain their upstream behavior. Run the Designer mock transport tests when provider clients change. They compare the request receipt to the captured HTTP body and require no credentials.

## 设计模式的分镜交付

用户需求、来源事实和参考素材用于生成创意简报与结构化分镜。执行图直接使用分镜，已生成的简报和分镜由对应节点发布。只有用户主动编辑或导入旧项目时才需要从表格恢复分镜数据。普通加载不会用表格覆盖道具归属、左右手、站位、服装特例和说话人等结构化信息。

人物卡的基础服装与分镜中服装的适用范围分开记录。局部出镜时，使用 `visible_slots` 列出可见的服装部位，空列表表示没有可见衣物。用 `reference_exclusion` 指明排除的人物卡。场景通过 `physical_id`、`fixed_features`、`anchors` 和人物的 `anchor_id` 保持一致。用 `received_by` 记录交接，用 `released_to` 记录放下道具。旧项目若缺少结构化字段，导入时需检查分镜。运行时不从自由文本猜测这些事件，创作阶段的错误仍可能影响成片。

每个镜头只使用自己的起始状态、动作节拍、结束状态、人物卡和场景图。交接动作要明确接触点、持有者和道具落点。镜头之间不传递已生成的视频、提示词或台词。需要动作参考时请使用独立上传的视频。成片顺序由合成节点决定。

人物仅有画外音时无需入镜。露出袖口等局部时，默认连接该人物卡。用户明确限定人物卡时，按指定列表发送，并在镜头提示中保留局部外观和服装要求。支持拼图的模型从最后一个可用人物槽开始合并，每张图最多四格。要求每图一个主体的模型不能这样处理。无法容纳必要参考时，在提交前说明限制，不静默丢弃人物卡。文件和时长检查不代表画面内容已通过验证。
