# 会话元数据查询示例

安装并激活后，在当前会话发送 `/session_metadata`，插件调用无参的 `await ops.session.metadata()`，输出 `{"session_id":"当前绑定会话","metadata":{...}}`。平台负责提供 SessionContext，插件不采集身份、不指定其他会话，也不调用模型或 ui.render。

将此目录的 manifest.json、extension.py、README.md、README_EN.md 放到 ZIP 根，用已有 AgentServer 扩展安装入口安装。插件订阅 `server.run_command`（匹配 session_metadata）和 `session.metadata`：命令 Handler 查询并返回 JSON；查询 Handler 原样 next，由平台 CORE 读取。

metadata 返回13个公开字段：session_id、title、type、mode、work_mode、project_id、created_at、last_message_at、last_user_message_at、message_count、pinned、pin_order、tags。时间为 Unix 秒；message_count 是已保存的消息计数，不是用户轮数。缺少标签时为 []；缺少资料、已删除或归档时 metadata 为 null。归属冲突、文件损坏或读取失败会报错，不伪装成 null。

返回独立普通字典/列表，修改它不会写回 metadata.json。tags 只读，增删改标签仍使用标签特性。目录、实时模型和运行状态使用已有专用 Ops；凭据、投递地址、checkpoint、原始 channel_metadata 等不返回。

验证：A会话存有标签时执行命令，核对两个 session_id 都为A、tags与已保存值相同；B会话执行只读B的数据。重复查询不修改文件。测试入口 `tests/unit_tests/extensions_v2/test_session_metadata.py` 使用真实ZIP安装、Registry、Ops、EventBus和现有读取/投影方法，数据来自隔离元数据文件，不依赖模型或UI。
