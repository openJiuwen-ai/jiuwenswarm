# 空引用报告无法润色（B_40）

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_40 / empty-citation-rewrite |
| 缺陷 | BUG20261224447426 |
| 关联模块 | `jiuwenswarm/agents/harness/common/tools/deepresearch_plugin/document_rewrite.py` |
| 关联 spec | [[S_26]] |
| 修订日期 | 2026-12-28 |

## 现象与根因

OfficeAce 报告生成后选区润色，两次原始请求均在 prepare 返回
`DOCUMENT_NOT_FOUND: report citation data is invalid`，请求统计的模型调用为 0。
原始日志包没有工作区报告和 final-result 快照，因此现场引用字段的具体形态仍未逐字节核实。

已独立复现的契约差异是：`report_bundle._extract_citations` 接受无引用结果，
`_externalize_binary_messages` 按原形态保存快照；`_load_final_result_citations`
却要求快照一定存在 `citation_messages.data` 列表。SDK 的空对象、缺失或 null
引用可以发布报告，但相同报告不能进入改写。

## 修复口径

仅在消费端兼容合法的空引用表示，不修改已落盘文件：

- 快照主体仍须为对象；`citation_messages` 缺失或为 null 时读取为空列表。
- `citation_messages` 为对象且 `data` 缺失或为 null 时读取为空列表。
- 非对象的非 null 引用字段、非列表的非 null data、损坏元素与超限数据继续拒绝。
- 路径、原文/快照哈希、引用身份及白名单规则继续执行。

该共用入口的三个调用点为 `prepare_rewrite`、commit 的 `_validate_affected_citations`
和已有版本登记的 `_register_existing_markdown`，均使用上述只读兼容口径。
主 Agent 新登记仍生成规范空列表；SDK、报告发布、前端请求和工具签名无需变更。

没有在生产端修改快照，是为了使已交付的历史报告可继续使用，并保留其原字节和哈希链。
错误卡分类和格式冲突后的上下文重试问题各自独立，不包含在本修复中。

## 回归验证

- `test_published_report_with_empty_citations_can_be_polished` 通过真实报告发布及
  prepare/commit，覆盖缺引用字段、null 字段、空对象、null data 和规范空列表。
  仅文件交付传输使用替身；独立检查选区替换、原稿/快照不变、父子版本与哈希。
- `test_prepare_rejects_malformed_empty_citation_snapshot` 检查非对象快照以及
  空字符串、布尔值、数字、数组等损坏引用类型继续被拒绝。
- `test_commit_rejects_unlisted_citation_with_empty_snapshot` 确认兼容空引用后，
  不在 final-result 白名单中的引用仍以 `FORMAT_CONFLICT` 拒绝且不发布子版本。

修复前新增用例为 8 失败、13 通过，失败均是 prepare 的原始引用校验错误；修复后
21 项新增用例通过。完整运行文档改写、改写工具、直接改写路径和报告发布四个相关
测试文件，结果为 428 通过、2 项既有跳过（10ms 截止时间竞态用例）；没有新增跳过。
环境与实际命令见本工作树的本地验证记录。

2026-12-28 在隔离 OfficeAce 实例完成真实 UI 和模型验收：真实发布函数生成
`citation_messages={}` 的受控报告，在预览中拖选完整段落并点击润色，经真实模型
改写后，commit 返回 `status=completed`、`report_delivered=true`，生成唯一 v2，
文件卡交付后可在浏览器打开新版本并看到改写正文。该请求为
`c4eda369-5f2a-4501-b9cf-ce1647048d28`；实际进程加载修复工作树的源码。
独立字节、哈希、版本、交付和 UI 校验共 13 项通过，确认原稿三件套、空引用快照及
选区外内容不变，父子版本关联正确，未新增引用。

该验收使用受控空引用样本，没有重新运行完整 SDK 研究。尚未完成故障机原始三件套
复测、可选 HTML 导出或 Windows 安装包验收，不代表已经部署或集成。

## 防错要点

生产端接受的合法空值必须在历史数据消费者中有一致语义；不能用 `or []` 将错误类型
一并吞掉。此类回归从真实产物发布进入消费者，不能只模拟 prepare 成功返回。
