---
id: S_05_agent-group-connector-install
title: 专家团导入与连接器安装校验规约
type: S
author: weichenhao
author_email: weichenhao3@huawei.com
modules:
  - jiuwenswarm/server/runtime
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/runtime/assets/adapters/agent.py
  - jiuwenswarm/server/runtime/extension_package_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/management_requests.py
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
---

# 专家团导入与连接器安装校验规约

## 导入与展示

`assets.import` 将通过校验的专家团保存到本地，并登记 `installed=false`。
结果含 `kind`、`id`，存在未就绪依赖时附 `pending_connectors`。
连接状态预览失败仍保留导入结果，安装时必须重新检查。

Web 上传时，若名单非空，显示连接器名称和重试方法，保留上传窗口并刷新本地列表。
名单为空或缺省时调用 `agent_groups.install`，仅在安装成功后通知会话专家团可用。
导入成功后，若连接器未就绪或安装请求失败，清空本地专家团搜索词并将安装状态筛选切回「全部」。
本地未安装的专家团可从详情页重试，无需再次导入。

## 安装与重试

包管理器先校验专家团，再汇总根清单和名册中全部成员（含负责人）的 `mcps[].connector`，
按声明顺序去重。仅 `state=connected` 视为就绪。任何依赖缺失或未连接时，
安装不得写入已安装状态，也不得启动成员记忆恢复。状态读取异常不能放行安装。

`agent_groups.install` 和兼容入口 `agent_groups.import_local` 均执行该校验。
后者在导入后自动尝试安装。依赖未就绪时，RPC 返回 `ok=false`、
`code=AGENT_GROUP_CONNECTORS_PENDING`、`pending_connectors` 以及双语错误键和参数。
已有安装记录不因连接状态变化被自动卸载。

## 手动创建与内置团首次安装

`agent_groups.create` 只保存本地定义。Web 随后请求安装，若连接器未就绪，
返回「我的专家 → 专家团」并显示已创建、尚未安装、待连接名单和重试位置。
此时不通知会话专家团可用。用户补连后可直接在详情页安装。

启动时，内置团缺少就绪的连接器只记录延期信息，不写入该团的 `.builtin_seeded` 标记，
继续处理其他内置团。下次启动仍可重试。内置团首次安装成功时，无论由启动流程还是用户发起，
都记录标记，后续启动尊重用户的卸载选择。本地团不写入该标记。
