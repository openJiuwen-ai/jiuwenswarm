# 将 Agent Memory 插件回合到 dev-stable

| 项目 | 内容 |
|---|---|
| 日期 | 2026-12-01 |
| 来源 | develop 的 general agent memory 插件，GitCode !11009 |
| 规约 | [S_27_agent-memory-plugin.md](../specs/S_27_agent-memory-plugin.md) |

## 移植范围与取舍

个人版 Work 与 Code 需要共用持久记忆。dev-stable 没有 develop 的会话装备运行时，适配器直接加载随包工厂，并将 Rail 的注册和卸载归到单个主会话。

原候选依赖 develop 版 agent-core。升级会替换稳定线已有的 Office、画像和任务工具接口。回合保留 dev-stable 的核心和 OpenTelemetry 版本，使用稳定核心的 Rail 生命周期与 JiuwenMemory 0.2.1 的 HTTP provider。SDK 精确版本与锁文件一致，确保源代码安装与 wheel 具有相同的协议。

Stock 与插件切换走同一个配置入口。Code 子代理继续使用自身的记忆策略。进程在首次选中插件时按需创建个人监听器，宿主凭据随配置的端点一起解析。部署回滚只需切回原提供方；备份文档与 SQLite 索引时应先停止进程。

## 兼容性与验证边界

插件沿用 develop 的项目键，支持已使用该坐标的数据。稳定线原有的 Coding Memory 继续使用自己的目录。早期试验版仅用 basename 标识项目，无法可靠推断同名项目的归属，回合不自动迁移这类数据。自定义身份若在早期版本共用了默认存储根，运维需先确认归属再迁移到相应的身份目录。

适配器测试经过稳定核心 DeepAgent 的真实 invoke 入口，用确定性模型及本地记忆服务替身观察召回注入、Work 回写和关闭后的下一轮。监听器测试单独经过真实 SDK 和本机存储，验证认证、重启与持久化。抽取质量、客户模型效果和生产负载需在相应部署环境评估。
