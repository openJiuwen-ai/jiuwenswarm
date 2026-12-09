# 合法长事实被大小检查丢弃，导致批次收尾退回继续执行

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-03 |
| 范围 | segment_inputs.py、test_segment_inputs.py、test_execution_contract_requests.py |
| 关联 spec | S_10_segment-state-and-inputs.md N13 |
| 测试基线 | 原实现新增回归7失败、1通过；修复后定向44通过，扩展978通过 |

## 现象与根因

OfficeAce 2026-12-03 约01:00任务的批次结果中，page_errors、handover、summary 被标记为 fact_invalid / fact_not_small_json。文件已发送，批次仍因字段校验降为partial，任务要求继续执行。该记录只处理字段大小导致的状态变化，不处理页面质量或后续重做的全部原因。

`segment_inputs._small_json` 同时负责有限JSON检查和序列化后UTF-8字节数不超过2048的检查。台账/批内输入装配及finalize的两处事实检查共用它；合法长诊断因此被丢弃，后置条件不足使原本ok的段变为partial。full不经过这项段事实大小检查。

## 修复决策与范围

只移除公共检查中的字节数判断，继续使用 `json.dumps(..., allow_nan=False)` 验证可序列化性。三个既有调用点同步生效，不调整入口、组批、聚合、发送、任务完成门或重跑逻辑。保留私有函数名和既有非法JSON诊断码，避免附带接口变化。

业务返回的partial以及delivery_status=partial保持原值；本修复只消除合法事实因长度而被丢弃或降级的原因。声明、类型、来源、路径、产物和后置条件校验继续有效。

## 回归证据与适用范围

Windows、仓库`.venv`、真实SDK Session/checkpointer/工具队列及临时文件；模型与文件传输使用现有测试替身。修改前备份位于`.scratch/fact-json-limit-removal-20261203/`，其中保留原有未提交工作区差异；未覆盖或回退其他本地改动。

新增长字符串、中文和嵌套诊断数组场景，覆盖根返回与handoff、批内输入、持久化重读及台账输入，分别验证ok/partial不被大小改写。现有SDK批次闭环增加长page_errors/handover/summary及delivery_status=partial，独立检查三个阶段各执行一次、发送一次、task_complete=true、next_action为空及根todo完成。非JSON、非有限数字、未声明事实、类型和路径拒绝由相关回归继续检查。

原实现的有效负向对照：`.scratch/fact-json-limit-red.log`，7 failed、1 passed；六个长事实用例在返回结果处失败，长回执批次由ok变partial，普通批次仍通过。

移除限制后的首轮`.scratch/fact-json-limit-targeted.log`为7 failed、37 passed：长事实已通过返回与装配，但新增测试将包含宿主run_dir的整个台账与业务事实作等值比较，断言范围有误。改为逐个核对所提交事实，未进一步修改实现。最终定向验证`.scratch/fact-json-limit-targeted-v2.log`为 **44 passed in 11.28s**，完整覆盖两份受影响测试文件。

定向命令：`.venv/Scripts/python.exe -u -m pytest tests/unit_tests/server/runtime/skill_turbo/test_segment_inputs.py tests/unit_tests/server/runtime/skill_turbo/test_execution_contract_requests.py -o addopts="--asyncio-mode=auto" -o log_cli=false --tb=short --show-capture=no -q`。

公共函数的三个同构调用点均已确认：台账/批内输入装配、finalize路径规范化前、finalize路径及schema检查后。扩展命令为`.venv/Scripts/python.exe -u -m pytest tests/unit_tests/server/runtime/skill_turbo/ tests/unit_tests/agentserver/test_skill_turbo_tools.py -o addopts="--asyncio-mode=auto" -o log_cli=false --tb=short --show-capture=no -q`，日志`.scratch/fact-json-limit-regression.log`：**978 passed in 103.46s**，无失败或跳过，包含前述44项，不累加统计。测试导入阶段的既有Alembic logging error与pytest用例结论分开记录。

当前spec已同步S_10，F_06保留旧实施记录并链接本修订。业务实现与修改前备份逐字比较，仅将字节数判断替换为JSON序列化和成功返回；原有query契约改动保留。未进行独立代码评审，未运行真实OfficeAce/模型端到端验收，未重启服务、提交、推送或发布。结论仅适用于本地候选及当前依赖；调用链或校验规则变更后需重验。


## 2026-12-04 上游增量整理

本记录前文为原工作区历史实施与测试证据。现将实际增量迁移到最新上游的独立工作树，原工作区保留；历史通过数不代表迁移候选已通过。

本修复的迁移候选基于 upstream/dev-stable 425427edd，定向回归已通过。共同验证环境、负向对照与扩展回归结果统一记录在 [F_14 的上游增量整理节](../features/F_14_batch-initialization-cache.md#2026-12-04-上游增量整理)，避免复制不同步的候选证据。
