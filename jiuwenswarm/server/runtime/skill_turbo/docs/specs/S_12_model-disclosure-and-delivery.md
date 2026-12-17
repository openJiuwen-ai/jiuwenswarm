# 模型披露与交付关联

| 项 | 值 |
|---|---|
| 类型 / 编号 | spec / S_12 |
| 修订日期 | 2026-12-17 |
| 关联 feature | F_09_model-disclosure-and-delivery.md |

## 指定技能的 Full 成功回执

显式 `__full__` 成功后返回 `mode=full`、`accelerator=__full__` 和 `steps`。
流式与非流式执行入口均在每轮开始时清空 `full_steps`，复用执行器时仅保留本轮记录。
按根节点直属子节点的执行回调顺序记录 `node` 和执行 `status`，无回调时返回空列表。
执行状态不代表页面质量或文件送达。节点输入、原始结果和产物内容不进入 `steps`。
契约阶段仅用于核算任务进度，不作为批次 `results` 返回。批次回执保持原格式。

## 请求级披露

[[S_14]] 将原始需求、阶段权限和任务级完成分离。原始请求经会话状态保存，工具执行前恢复契约并绑定。
普通与 Flash 的完成判定共用 CompatibleTodoModifyTool，skill_complete 调用同一函数；阶段完成与整项任务交付分别判定。
剩余工作交回现有 Agent，不新增 TaskExecutionRail 业务拦截或接续调度。发送 owner 在实际确认路径持久化文件版本，
失败/未知回执不记录成功，模型自行返回 delivery_confirmed 不构成任务交付证据。

`SkillAcceleratorRail` 复用 `collect_accelerator_catalog` 的已解析声明，与宿主
`SkillUseRail.get_skills_for_session(session)` 取交集；无效声明不得落入 legacy 指南。
进程共享工具卡及 Flash 懒加载导航保留通用模板，实际 ModelCallInputs.tools 使用深拷贝。
目录 section `skill_accelerators` 的排版优先级为41，回调在SkillUse(95)/Retrieval(94)之后。
原生skills section被隐藏时不显示目录；Flash选择rail同时隐藏两个目录section。
空集合、禁用、卸载移除旧section。配置通过adapter注入，不在模块读取全局配置。

配置：enabled、catalog_enabled、load_appendix_enabled，后两者默认true；
catalog_line_budget默认96字符/行，catalog_max_per_skill默认8条/技能，两种预算分别实施。
renderer按order排序并标记review；last-good只授权展示，执行重新核验当前定义。

有清单技能可按场景、前提和进度选段，无需用户加速关键词；普通工具和段可交替，
显式禁用、普通流程及其他技能选择仍有效。无清单技能与query-only/__full__保留legacy。
中英文指南、工具参数说明和加载附录区分完整技能执行、阶段执行、显式批次及能力查询。
__full__ 的需求只经 query 传入，省略 params（包括空对象）、accelerators 及 auto_batch=true；
仅传 skill 是能力查询，fresh_start 不负责选择入口。用户限定执行方式时，纠正参数不得擅自改变该约束；
不能满足时如实说明。不枚举特定业务的用户措辞，也不将 __full__ 混同于普通阶段自动组批。
PPT完整交付为目标，中间段成功不完成todo；SVG段不扩展为native/template_fill替代。
局部改稿不调用generate；合法完整单页集合可首次export，输入排除沿用第五步。
export的next_steps为空表示PPT内部无后续段，更新外层todo的文字放continue_hint；活跃外层todo仍阻止Flash自动结案。
第七步按 [[S_13]] 的batch_enabled开关披露批量及步骤force；仍不自动选首段，不新增单段顶层force。新增独立交付物先成功创建新todo，再串行调用。

用户明确要求执行技能完整流程（包括 Turbo 完整流程）时，优先使用 `__full__`，即使一次组批可以覆盖全部阶段。仅要求完整交付物不构成执行模式约束。
用户未指定执行模式且后续步骤及输入获取方式已经明确时，优先一次调用多个阶段。用户限定执行范围、要求中间检查或需要根据结果决定后续步骤时，在对应边界停止。
模型明确选择普通起始段后，省略/null auto_batch 默认沿 batch.auto_next 组批；true 显式要求组批，false 精确单段。
「先做某一步」也可能限定范围，不要求用户说出「单段」；只准备或只生成不导出时传 false，
先出大纲确认再生成时启用 outline_review 并保留大纲边界。显式列表仍由模型选择。
加载附录披露后继、三态及起始段参数语义。batch_enabled=false 时省略模式保留单段，
实际请求工具卡同时移除 accelerators 与 auto_batch，不披露自动组批调用。

### PPT 入口选择

Flash 与 Deep 使用当前会话可见的 `pptx-craft` 声明决定调用方式。没有声明的历史整流程包生成完整新稿时仅传 query，
无需加速关键词，由 planner 选择根节点。显式 `__full__` 仍走原整流程入口。误传分段参数返回
`unsupported_accelerator`，不把局部请求扩大成整套生成。只需大纲、编辑已有文件、翻译、模板包、图片转换及指定标准流程时加载标准技能。
关闭技能、非法清单及没有启用阶段的清单均不得触发历史整流程指南。独立的 `pptx-craft-turbo` 仍遵循自身的关键词条件。

未指定执行模式时，分段版 PPT 的完整生成请求披露一次 prep/auto_batch=true 调用，默认连续 prep→outline→generate→export。
分段示例只在该技能分段可用时加入模型指南、工具描述和对应技能附录，其他技能声明分段不会触发 PPT 示例。
outline_review 默认 false；仅用户明确要求人工审阅、本人确认或自行修改大纲后再生成时设 true。
内容准确性检查、让 Agent 按要求修改后直接生成不构成人工审阅请求。true 时 outline 弹卡等待，
恢复后返回外层处理改稿或确认，不能自动把修改要求当作批准；false 时不弹卡、不返回外层。
同一交付物沿用一个外层 todo，不因自行拆阶段或例行检查停批；只生成大纲使用显式 prep/outline 列表。
用户明确只准备、只生成不导出、等待确认或指定 __full__ 的要求继续有效。
仅限制加速阶段不缩短交付目标；混合模式按契约 steps 的 standard/turbo 与声明 requires 交替执行。
“只交付大纲”的 prep/outline 示例仅适用于两段都获准加速。“仅大纲加速”先标准准备，生成合法
prep_state_path 后用 outline、auto_batch=false，随后标准制作/导出；调用指导和根加载附录均披露该示例。
范围拒绝的模型可见接续见 [[S_14]]；不能将 execution_scope_violation 当作整任务转标准的依据。
该规则同时进入请求级系统指南、工具描述及根技能加载附录；batch_enabled=false 时不披露组批示例。

## 根技能加载附录

复用SDK根技能加载事件判断，仅成功skill_tool根SKILL.md、请求可见且有有效启用声明时追加。
稳定marker保证幂等。保留ToolOutput.data的skill_content、目录和layout；更新data.content
与实际ToolMessage.content。未预置data.content时使用SDK已渲染ToolMessage正文，避免漏普通根加载。
附录给出完整schema、前提、适用范围、产出、handoff及只读进度，不调用执行段。
进度仅通过显式output_dir、实际todo及同card/session的SkillRunLedger.current读取；
没有任务和读取异常分别表示no_progress/unavailable。零open、零save、零新任务。
AbortError和取消透传。

## 交付与事件

普通段delivery_confirmed仍由当前holder发送owner产生。PPT owner补充delivery_evidence：
准确路径、sha256、发送状态、实际尝试及new_delivery。引擎记录真实send_file_to_user子调用ID和参数；
结果保留owner；后处理失败仍保留可信发送事实，业务失败与交付事实分别报告。已完成跳过保留historical_delivery；历史确认还须路径/hash对应当前文件，改稿后不冒充已投递当前内容。零新发送和新总结。
常规台账写失败不否定已确认发送。历史journal或去重回执确认不冒充本次新投递。

外层工具每次调用先清pending。只有ok、success=true、可信确认、没有remaining/next_steps、
非already_done且owner给出new_delivery=true时排队总结。pending整体保留summary与
任务/调用/owner/文件/回执归属；取出回填不得丢字段。rail再次核对本次结果与外层工具ID。
交付总结和Flash收尾读取业务状态：优先biz_status，未归一化时回退status，必须为ok。
ToolResultNormalizeRail(priority82)先于总结rail执行，归一化后的status=success仅表示工具调用成功，
不得替代业务完成判断；partial等业务状态仍不得触发交付总结或自动收尾。

单段/批次仅在原始任务明确task_complete=true、业务ok、真实新增交付已确认且没有当前任务余段时，使用既有display通道给模型简洁的交付摘要、真实质量状态与full同源收尾提示。原始results/facts/provenance/ledger/诊断及恢复字段完整保留；携带错误详情的失败批次按 [[S_13]] 展示错误及接续事实，单段 blocked 且 success=false 时，若有 error 或 next_steps，使用 display 展示阶段标识、错误和接续信息，保留已有 display。其余非完成分支不切换展示。delivery_status=partial及降级/错误数量如实披露，不把执行partial改成ok。活跃当前待办仍须更新，其他待办正常继续；不自动修页或重复发送。

已完成交付的batch在没有其他待办时使用专用收尾提示：本次任务结束，基于已有摘要和检查记录收尾，
不重新读取PPT/大纲，不检查、运行补修脚本或直接/间接重新发送；已知未完成项如实披露。
系统交付总结仍只发送一次，模型不复述。仅剩当前任务待办时按原规则更新后结束；有其他待办时仍用
既有继续提示。此变化只调整batch的display文本，不修改full、单段、任务完成或partial交付判定、
finish_request、工具权限与程序收尾接口；模型仍自行决定后续动作，不保证绝对耗时或必然遵守提示。

内层事件可选turbo_context关联skill/task_key/accelerator/outer_tool_call_id；总结llm_output
可选turbo_delivery携带完整pending。adapter解析保留这两个字段，不新增事件类型。
这些字段为后续Relay消费者提供依据，不能单凭success、文件存在或历史marker推断当前交付。

## SDK顺序与Flash收尾

目录回调priority93；加载附录在StreamEvent(80)之前；总结priority79在其之后。
新SDK支持callback_priority时，加载hook使用85；当前安装openjiuwen0.1.16不支持该扩展，
同一披露rail的加载hook使用93，仍满足附录→tool_result因果顺序。
总结rail无初始化副作用，直接使用79兼容实际SDK，不能按旧注释理解为数字越小越先执行。

Flash的finish_request仅修改请求级schema，执行前剥离。段结果必须确认本次交付且没有
剩余段、already_done、活跃/剩余外层todo，才可在历史追加及steering检查之后force_finish。
历史和文件去重各自独立；中间结果、暂停、异常、未知投递结果不复用旧pending。
Flash对简洁display沿用既有“仅当前交付物完成”的提示范围处理，模型ToolMessage不得因此重新展开整个原始回包；finish_request、外层待办及steering门槛不变。
无其他待办的已完成batch专用提示保留到最终ToolMessage，不替换成通用的继续工作提示；不增加强制结束分支。

## 消费边界

full 节点若因绑定失败或需要标准编辑而终止，可通过现有异常 _partial_artifact 的 info.standard_handoff
返回 status=blocked 和非空 reason；不得附带交付文件或声称已完成编辑。外层在记录 full
成功之前检查该显式交接，返回 success=false/status=blocked、原样 standard_handoff，并以失败结果
交执行契约核对剩余工作。不追加“任务已结束、不要继续交付”的生成流水线收尾提示，
不排队成功交付摘要，避免阻断主控按已确认目标继续标准工作。机制不识别特定技能名或用户措辞。

Relay packages/api的归属核验和最终替换门槛变更已由用户排除，本阶段不修改该消费者，
也不将此前候选补丁视作当前待办。不能据上游字段已产生就宣称Relay新消费门槛已集成；
此前补丁及隔离测试仅作为历史参考保留在技能侧turbo目录。
