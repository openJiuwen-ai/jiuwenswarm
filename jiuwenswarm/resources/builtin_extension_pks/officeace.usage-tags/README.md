# OfficeAce 用量归属

在模型 HTTP 出口写入 `x-officeace-client` 和 `x-officeace-message-meta`，供 OfficeAce 用量明细与对账使用。

触发方式：

- `chat.request`：保存本轮 `scen`、客户端、会话、调用编号和用户原文；
- `model.before_http`：每次模型 HTTP 调用前提交对账请求头。

插件异常、卸载或无匹配素材时不阻断模型调用。
