# full 标准工作交接的失败语义与模型可见上下文

| 项 | 值 |
|---|---|
| 日期 | 2026-12-03 |
| 范围 | skill_turbo_tools.py 的 full 结果包装；技能侧 P3 文档生命周期 |
| 关联规约 | S_12_model-disclosure-and-delivery.md |

## 故障与修复边界

16:07批次PPT首次生成后，重做P3再次复制模板并open_pptx，遇到同一请求已绑定旧副本的冲突；通用fallback随后复用旧文稿并再次导出。技能侧修复将已有可靠任务记录的生成重入转标准Live编辑，不实现另一套Turbo编辑算法，绑定失败或交接均使用现有FallbackContractError终止当前绘制和后续导出。

真实full公开入口测试进一步暴露：full工具包装只依据流程结束构造success=true，异常标准交接信息未进入模型最终ToolMessage。因此技能侧P3将交接附在既有异常_partial_artifact.info.standard_handoff，引擎继续使用现有异常产物收集机制；这里只在full记成功前读取显式status=blocked、非空reason的standard_handoff，返回success=false/blocked及原始交接，不识别技能名、不改force或阶段规划，不触发通用fallback、不排队成功交付摘要。

模型视图通过既有display通道保留标准工作上下文，避免失败渲染只留下笼统错误。执行契约仍经finish_call以失败结果核对剩余工作，不调用生成交付完成收尾包装。正常full、其他技能、缺失/不完整交接标记继续既有路径。

## 验证与限制

test_full_standard_handoff.py覆盖两种技能名的真实公开工具调用、状态归一和最终模型渲染，及不完整/成功元数据负例。技能侧test_document_lifecycle.py通过实际full和批次入口验证同轮复用、新轮重绑、其他文稿切换、切换失败、显式独立副本及交接后的原生编辑/保存目标；文件副本由项目真实CLI生成并独立读取字节和回执，MCP与模型仍为隔离边界。未重启服务、未执行在线OfficeAce模型任务，不宣称标准编辑算法由Turbo自动执行。

修改前快照：技能侧 .scratch/ppt-lifecycle-before-20261203/skill_turbo_tools.py。引擎扩展回归1079 passed（155.60秒，.scratch/full-handoff-regression.log），含新增5项包装与模型视图验证；技能侧冻结目录后的最终合并回归391 passed、84 warnings（378.24秒，.scratch/ppt-lifecycle-final.log），含22项生命周期测试及既有业务回归。MCP绑定测试43 passed；额外merge-seam组合中的符号链接用例因Windows EPERM失败，未绕过。全仓Biome、依赖/类型及Git Bash路径检查未通过，详见技能侧.scratch/ppt-lifecycle-verification.md；不以定向测试代替全仓门禁结论。


## 2026-12-04 上游增量整理

本记录前文为原工作区历史实施与测试证据。现将实际增量迁移到最新上游的独立工作树，原工作区保留；历史通过数不代表迁移候选已通过。

本修复的迁移候选基于 upstream/dev-stable 425427edd，定向回归已通过。共同验证环境、负向对照与扩展回归结果统一记录在 [F_14 的上游增量整理节](../features/F_14_batch-initialization-cache.md#2026-12-04-上游增量整理)，避免复制不同步的候选证据。
