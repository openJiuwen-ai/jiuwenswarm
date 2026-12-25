# 当前会话标签示例

将本目录的 `manifest.json`、`extension.py`、`README.md`、`README_EN.md` 放在 ZIP 根目录，通过现有扩展管理入口安装，包 ID 为 `example.session-tags`，当前示例版本为 1.1.0。在有权访问的现有会话中依次发送：

```text
/session_tag add 待处理
/session_tag read
/session_tag rename 待处理 已完成
/session_tag read
/session_tag remove 已完成
/session_tag read
```

添加返回 `{"tags":["待处理"],"changed":true}`；读取返回 `{"tags":["待处理"]}`；重命名返回 `{"tags":["已完成"],"changed":true}`；删除返回 `{"tags":[],"changed":true}`，最后读取为 `{"tags":[]}`。其他已有标签保留；重复添加或删除不存在的标签返回 `changed=false`。

平台原生请求收集并绑定当前会话和用户身份。插件只订阅已有 `server.run_command`，在 Handler 调用 `ops.session.tags()` 或 `ops.session.tag(label, action=...)`，触发对应的 `session.tags` / `session.tag` 事件。示例也订阅这两个内部事件，通过 `next_handler` 调用默认 CORE；不自行构造 SessionContext、不写文件、不进入 `ui.render`。

标签使用 Unicode NFC、去首尾空白、区分大小写，单项 1～64 个字符，每会话最多 32 项；控制字符拒绝。标签是当前会话共享数据，不是权限。失败返回 `{"error":"错误码"}`；缺少可信身份、跨用户、生命周期屏障或损坏数据不会伪装为空集合。

在 `on_change` 中可构造新输入改写合法的 `tag`、`action`、`new_tag`，也可在 next 前返回 `{"deny":"原因"}`。查询和写入均消费事件链最终结果；默认 CORE 负责实际读写，USER 可接管处理或调整返回值。会话仍由 Ops 绑定。链内不会重新匹配 Handler；需要新的匹配链时再次调用 Ops。

标签事件不依赖私有调用帧。取消沿用普通异步调用语义，已开始的存储线程可能继续完成写入，需要时再次 read 确认。

本期提供当前会话读取、添加、删除、原子重命名；列表查询和按标签筛选不在范围内。验证时可以独立检查该会话 `metadata.json` 的 `tags`，并在卸载/重装示例后读回，确认数据归会话所有。

代码调用：`await ops.session.tag("待处理", action="rename", new_tag="已完成")`。重命名一次落盘、保留原位置，不增加数量，满 32 项也能修改。旧名不存在返回 TAG_NOT_FOUND，新名已被其他项占用返回 TAG_ALREADY_EXISTS，均不改文件；同一规范名称返回 changed=false。成功后再次用原旧名重试会报 TAG_NOT_FOUND，应先读回。

名称含空格时，命令使用 `/session_tag rename "待 处理" "已 完成"`；命令按标准引号解析恰好两个名称。缺参数或引号不完整返回 EXPECTED_RENAME_OLD_AND_NEW。原有 add/remove 对含空格标签的输入方式保持不变。已有 1.0.0 示例可通过现有管理入口更新或卸载后安装 1.1.0；会话标签数据保留。
