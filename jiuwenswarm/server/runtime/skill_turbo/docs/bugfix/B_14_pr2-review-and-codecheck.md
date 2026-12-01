# PR2 检视修复与流水线编码问题

| 元信息 | 内容 |
|---|---|
| 类型 / 编号 | bugfix / B_14 |
| 日期 | 2026-12-01 |
| 关联 | [[S_02]]、[[S_08]]、[[S_13]]；PR #11316 |

## 问题与修复

CR-1：普通段和批次父会话 write_stream 的普通异常会中断流消费。局部记录 warning 后继续消费，
保留 AbortError 和取消透传，正常完成段验收、台账保存和最终结果返回；沿用 legacy 的降级思路。

CR-2：批次从 child._segment_ledger 取回台账的旧代码已失效。子段实际通过 ledger_override
共享批次持有的 Ledger 对象，删除旧读取，保留段前读取持久化较新版本的机制。

CR-3：state.cursor 已被改成 index，随后比较恒真。循环前固定 resume_cursor，恢复信息仅交原暂停段，
保留首轮正常返回后清空 resume_ctx 的逻辑。

PPT 拦截：精确单段和显式批次曾跳过模板/选区兜底。恢复统一拦截，在创建执行实例和业务目录前
引导标准流程；保留 PPT 限定，Word/Excel 模板与编辑用语不误拦。

附件 PR2 流水线报告包含 74 项：类型判断 8、行宽 46、条件复杂度 16、受保护成员访问 2、
推导式复杂度 1、变量遮蔽 1。按报告范围局部处理，不运行全仓格式化：

- 布尔字段改用 isinstance；整数检查额外排除 bool，保留严格参数与断点校验。
- 复杂条件按验证顺序拆分，保持失败错误码、空值处理和短路保护；多层推导改为显式循环。
- 长提示词仅调整源码换行，字符串内容保持不变；只调整表达形式的文件通过 AST 等价核对。
- 转发改用已有 artifact_holder 和新增只读 segment_task_key 门面，去除工具层两处 _executor 访问。
- 移除 _progress 中重复的 AbortError 导入，保留模块级同源异常和原有透传。

## 验证与范围

在 PR2 独立工作树修复，不迁入原工作区的 execution_contract / PR3 改动。
使用 Python 3.13.14、锁定的 agent-core 228bd7da2 源码及现有 venv 其余依赖。

- 修复前：新增写流和 PPT 拦截回归共 13 failed、12 passed，失败来自原问题。
- 首轮：工具入口、批次、声明、模型接入、自动批次共 239 passed。
- 完整 SkillTurbo、Deep/Flash、流来源、工具协议及 HITL/恢复回归共 1111 passed（51.84s）。
- 新增错误类型与合法指纹组合、布尔批次上限拒绝、任务标识转发、原恢复游标参数观察。
- 附件涉及 12 个源文件，逐项核对报告位置，并检查修改行行宽及条件数量；未使用屏蔽注释放行。

测试使用临时技能和隔离存储，模型及外部发送使用替身。未进行真实模型、真实网络断连或产品 UI
验收；本地条目核对不代表远端流水线已运行通过，远端结果应对应推送后的提交重新确认。

## 后续 CodeCheck 复查（2026-12-01）

09:06 导出报告另列 4 条 G.EXP.04：Flash 完成判断、段附录字段投影、批次可信交付筛选、
工具结果剩余工作判断。字段元组先赋给局部变量，生成器/推导式保持单行；可信交付筛选改为普通循环。
保持原字段、顺序、短路条件与返回结果，不增加新兜底或屏蔽规则。

复用锁定 SDK 与原 venv，运行 test_flash_delivery_summary、test_ppt_delivery_summary、
test_batch_execution、test_accelerator_model_integration、test_segment_tool_boundary，
结果为 229 passed（19.48s）。修改行均不超过 120 字符，相关推导/生成器子句保持简单单行。
日志为本机临时目录 pr11316-fixes-0c18d2bdfbd341b6b35229b1c4581ce4/followup-regression.log。

## 批次恢复前缀校验修复（2026-12-01）

恢复批次现在仍校验原调用、批次定义、身份和源码指纹，但从保存的 cursor 开始执行运行前提检查。
已完成前缀只恢复其 fact/artifact 声明，不重新检查已经消费过的 workspace_file；当前和后续步骤的
实际依赖仍严格校验。新增用例覆盖完成段独占文件删除后继续恢复，以及当前恢复段文件删除后返回
artifact_missing。批次执行回归 69 passed（10.58s）。

## PR 文件数拆分（2026-12-01）

按用户确认，将 768f32139 的技能记录缺失修复、四个对应回归用例和 B_15 记录从本 PR 移出，
供后续 PR 与剩余代码一起提交。执行器恢复为目标分支原实现；其他检视与 CodeCheck 修复保留。
技能记录缺失时仍可能触发 async generator raised StopIteration，此缺陷不在本次合入范围内。
原提交保留在 Git 历史中，后续可提取其补丁并重新验证；本次不创建或推送新的修复 PR。

移出后运行完整 SkillTurbo 模块及原有 HITL/ReAct、TIE 改写、中断恢复、resume usage、
tools、prompt disabled 六组回归，1055 passed（100.40s），退出码 0。环境沿用锁定 SDK 与
现有 venv；日志为上述本机临时目录中的 defer-unknown-skill-regression.log。
