# 当前会话标签示例

将本目录的 `manifest.json`、`extension.py`、`README.md`、`README_EN.md` 放在 ZIP 根目录，通过现有扩展管理入口安装，包 ID 为 `example.session-tags`。在有权访问的现有会话中依次发送：

```text
/session_tag add 待处理
/session_tag read
/session_tag remove 待处理
/session_tag read
```

添加返回 `{"tags":["待处理"],"changed":true}`；读取返回 `{"tags":["待处理"]}`；删除返回 `{"tags":[],"changed":true}`，最后读取为 `{"tags":[]}`。其他已有标签保留；重复添加或删除不存在的标签返回 `changed=false`。

平台原生请求收集并绑定当前会话和用户身份。插件只订阅已有 `server.run_command`，在 Handler 调用 `ops.session.tags()` 或 `ops.session.tag(label, action=...)`，触发对应的 `session.tags` / `session.tag` 事件。示例也订阅这两个内部事件，通过 `next_handler` 调用默认 CORE；不自行构造 SessionContext、不写文件、不进入 `ui.render`。

标签使用 Unicode NFC、去首尾空白、区分大小写，单项 1～64 个字符，每会话最多 32 项；控制字符拒绝。标签是当前会话共享数据，不是权限。失败返回 `{"error":"错误码"}`；缺少可信身份、跨用户、生命周期屏障或损坏数据不会伪装为空集合。

在 `on_change` 中可以改写 `event.event_input["tag"]` 或在 next 前返回 `{"deny":"原因"}`。`action`、会话和调用身份受保护。提交后自行构造成功、拒绝或新集合不会替代真实持久化回执。

本期提供当前会话读取、添加、删除；列表查询和按标签筛选不在范围内。验证时可以独立检查该会话 `metadata.json` 的 `tags`，并在卸载/重装示例后读回，确认数据归会话所有。
