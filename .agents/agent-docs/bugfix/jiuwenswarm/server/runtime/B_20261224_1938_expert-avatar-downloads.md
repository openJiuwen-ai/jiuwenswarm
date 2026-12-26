---
id: B_20261224_1938_expert-avatar-downloads
title: 专家目录头像通过签名下载降低响应体积
type: B
author: zhangyaomaggie
author_email: zhangyao128@huawei.com
modules:
  - jiuwenswarm/server/runtime
files:
  - jiuwenswarm/server/runtime/extension_package_manager.py
  - tests/unit_tests/server/extensions/test_extension_package_hub.py
designs: []
design_note: 用户已批准工作区 expert-catalog-avatars 修订 2，复用专家团现有的签名下载契约。
---

# 专家目录头像响应修复

专家列表和详情将包内图片编码为 Base64，Hub 头像补齐分支也可能返回内联位图。多图响应可超过 Gateway 普通 WebSocket 出站队列的 2 MiB 预算。

本地专家列表和详情通过现有 `resolve_package_avatar_url` 读取头像。Hub 列表和详情完成组装后将剩余内联位图转为租户缓存的签名下载 URL。已有 HTTP(S) 地址继续直接加载，小 SVG 采用专家团既有的 64 KiB 限制。签名地址只写入响应。ZIP 上传导入继续使用包内文件和原有暂存路径。

验证在 Windows 仓库虚拟环境执行。新增用例通过真实目录读取构造五个带 512×512 PNG 的专家，使用真实本地 Web HTTP 下载入口校验列表及详情的头像。对照响应在同一份卡片上替换回原图 Base64，以隔离头像传输体积变化。

- 本地列表从 5,253,250 字节缩小到 3,935 字节。
- 内置资源列表从 5,254,900 字节缩小到 3,945 字节。
- 列表和详情共 20 次 HTTP GET 均为 200，MIME 为 image/png，下载字节与原图一致。
- 新增六项用例全部通过，覆盖本地、内置、Hub、Hub 已安装副本的头像补齐及已有 HTTP(S) 地址。
- 现有头像解析器的 18 项用例通过。前端 agentManagement 的 45 项通过，布局测试 71 项通过、1 项失败，失败是 InputArea 技能选择锁的源码正则断言，相关前端源码与测试均无本次修改。

现有扩展包全文件回归在专家团安装测试出现失败，随后初始化内置技能时遇到 Windows 长路径错误，已中断该宽范围运行，改用头像及 ZIP 导入的定向用例。定向回归 9 项通过、1 项跳过、1 项因已安装 openjiuwen 缺失 SymphonyConfig 失败。ZIP 导入、插件头像和原图下载通过。实际部署的企业 Gateway 与浏览器页面联调尚未执行。
