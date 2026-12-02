---
id: B_20261202_1120_wps-closed-document-leaves
title: WPS 关闭的文档仍挂在打开的文件列表里，名称显示为 null
type: B
modules:
  - packages/jiuwenswarm-office-addin
files:
  - packages/jiuwenswarm-office-addin/src/wpsDocument.ts
  - packages/jiuwenswarm-office-addin/src/wpsPane.ts
  - packages/jiuwenswarm-office-addin/src/wpsDocument.test.ts
  - packages/jiuwenswarm-office-addin/src/taskpane.wps-presentation.test.ts
designs: []
design_note: 文档登记靠侧边栏续租、租约到期即撤销的既有约定不变；WPS 侧边栏在文档关闭后自己停止续租，文档再打开时重新登记。无独立设计文档，取舍记录在本文。
author: zhiwen
author_email: sunshinehzw@gmail.com
---

# WPS 文档关闭后，侧边栏不再替它续租

## 现象与影响

关联 [Issue #7586](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7586)。WPS 里关闭一份打开过 WorkSwarm 侧边栏的文档后，其他文档侧边栏"打开的文件"列表里仍有它，名称显示为 null。

同一原因也让关闭的 WPS 文档一直算作打开：其他会话仍能给它发消息（[Issue #7356](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7356) 的拒绝只在文档的登记撤销后生效）。

## 关联设计与当前契约

侧边栏把自己的文档登记到一个会话（`client.attach`），每 30 秒续租（`client.renew`）；服务端在 120 秒没有续租后撤销登记，`client.list` 只列出登记中的文档。侧边栏每 5 秒重读文档名，名称变了就重新登记。

Office 在文档关闭时销毁侧边栏页面，续租随之停止。WPS 不同：外壳（`public/wps/shell.js`）为每个文档建的侧边栏在整个 WPS 会话里一直保留，文档关闭后页面仍在运行。

## 根因与修复决策

根因：WPS 侧边栏不知道自己的文档已经关闭，继续续租；重读文档名时，已关闭文档的 `Name` 为 null，`String(null)` 得到 "null"，侧边栏把它当作改名，用 "null" 重新登记。

修复决策：WPS 侧边栏每 2 秒按文档标识在打开的文档中查找自己的文档。

- 找不到时重新加载页面：页面离开时断开连接，续租停止，租约到期后服务端撤销登记，文档从列表消失，发给它的消息被拒绝。重新加载后的页面显示"这个窗格的演示文稿已经关闭"，并继续每 2 秒查找，文档再次打开时重新加载，在新的文档对象上重新登记。
- 读文档名时也按标识重新查找，文档已关闭则抛出"已经关闭"，改名检查跳过这一轮，不再登记 "null"。
- 查找本身出错（如 WPS 正忙）不算关闭，下一轮再查。

未采用的方案：外壳监听关闭事件并删除侧边栏（关闭前事件可被用户在保存提示里取消，且各 WPS 组件的事件名不一）；服务端在连接断开时立即撤销登记（目录不感知连接断开，属于更大范围的改动）。

已知限制：从关闭到从列表消失最多需要一个租约（120 秒），与 Office 一致。修复前已经打开的侧边栏仍运行旧代码，需要重启 WPS 后生效。

## 回归证据与适用范围

- `wpsDocument.test.ts`：文档关闭后按标识查不到、再打开后查得到；关闭检查在第一次发现关闭时只触发一次，查找出错的那一轮不算。`taskpane.wps-presentation.test.ts`：文档未打开时侧边栏说明已关闭，不再给出重试按钮。
- 真机（Mac WPS 演示，本地服务）：修复前，关闭乙.pptx 后，甲.pptx 侧边栏列表出现 null 且一直保留。修复后，丙.pptx 用新侧边栏打开再关闭，甲的列表在租约内显示"丙.pptx"，到期后丙从列表消失，没有出现 null；重新打开丙并显示它的侧边栏，侧边栏自动重新登记，列表里丙又回来了。
