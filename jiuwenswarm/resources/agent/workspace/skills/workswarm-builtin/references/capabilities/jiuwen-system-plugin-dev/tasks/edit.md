# 修改系统插件

## 定位修改范围

优先使用用户指定的源码或 ZIP。只有插件 ID 时，通过[实例查询](../guides/installation.md#查询实例)定位安装副本。有多个候选且无法确定目标时再询问用户。

在工作区创建副本，先读插件根目录的 `CAPABILITY_CHOICES.md`，按记录定位相关代码。缺少记录或记录与实现不符时，从 `manifest.json` 的入口追踪到处理函数。只查本次改动涉及的接口。

## 核对宿主版本

声明了 `requires.host` 时，按[宿主版本](../guides/source-reading.md#确认宿主版本)核对兼容范围。组合包检查根声明和所有启用成员。可使用 Core 的 `openjiuwen.core.extension.versions.specifier_matches(version, specifier)` 比较。无法取得版本时，说明兼容性尚未确认。

**已知不兼容时，修改前先征求用户同意。** 说明当前版本、插件要求和改完仍可能无法运行的风险，询问是否继续开发并仅交付未验证的 ZIP。获得同意后，按当前版本的接口修改，保留原有版本限制。完成后只做[结构打包](../guides/verification.md#只检查包结构)，注明未验证、未安装，跳过安装和效果确认。

## 更新插件

按[版本规则](../guides/package-development.md#选择插件身份)更新工作副本。同步 DSH 原版时，按[转换流程](dsh-convert.md#定位原版)对照原版注册的入口，补查变化和遗漏，保留本地定制。原版变化与用户已有选择冲突时，请用户确定保留哪种行为。
