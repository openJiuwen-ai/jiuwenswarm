# 两个运行域的组合包

只有核心效果同时需要 Gateway 和 AgentServer 的事件或 Ops 时才使用组合包。
有前端页面不等于需要 Gateway；domain 由真实事件、Ops 和生命周期归属决定。

## 1. 拆分职责

- Gateway 成员只处理 Gateway 已有的请求、连接、客户端、应用入口或桌面能力。
- AgentServer 成员只处理会话执行、上下文、团队、工具或 AgentServer WebUI 能力。
- 两个成员不能共享进程内对象、Ops 或临时状态；协作必须使用平台已有业务链路。
- 对用户仍交付一个 ZIP，但根和每个成员都有独立身份、版本、依赖和状态。

转换或设计前分别列出每个成员的事件、Ops、输入输出、状态和验收动作。
如果一端只是为了放一个页面而没有真实能力需求，回到单域方案。

## 2. 目录和 manifest

```text
system-plugin/
├── manifest.json
├── README.md
└── plugins/
    ├── agentserver-member/
    │   ├── manifest.json
    │   └── plugin/extension.py
    └── gateway-member/
        ├── manifest.json
        └── plugin/extension.py
```

- 根 manifest 使用目标 Core 支持的 bundle 声明和非空 members，不写假的根 domain 或 Handler 入口。
- 每个成员声明一个真实 domain、自己的 ID、版本、入口、UI 和依赖；成员 ID 不重复，也不与根 ID 相同。
- 成员入口分别导入所属域的公开类型，并提供自己的 `create_extension()`。
- 成员间真实硬依赖写入成员 `requires.packages`，不因同处一个 ZIP 就增加依赖或制造环。
- 包内导入继续使用相对导入；成员不能通过修改 `sys.path` 导入另一成员的源码。

字段和 bundle 校验以目标 Core 的 manifest、bundle reader、dependency planner 与直接测试为准。

## 3. 测试和安装

对根目录运行同一份 `finalize_package.py`。测试至少证明：

- 根声明、成员声明、入口和依赖图能够被目标 Core 读取。
- 每个成员由所属域真实加载，事件、Ops 和失败语义正确。
- 两域协作通过已有业务链路完成核心效果；只验证一个成员不能称为整体通过。
- 需要的启动顺序、重载、断开和清理符合目标版本实现。

安装整个 ZIP，不拆成两次单域安装，也不为绕过入口限制伪造根 domain。
安装前核对目标版本的 CLI、Web 或市场入口是否支持组合包；不支持时交付已验证 ZIP 并说明具体缺口，
不能另写管理客户端或把未安装说成已经生效。

安装后检查根 ID、版本、整体状态以及每个成员的 domain、活动版本、安装目录和报告；
`pending`、`partial`、`failed` 或只重载一个成员都不代表组合包已完整生效。涉及界面时继续执行主流程的用户确认。
