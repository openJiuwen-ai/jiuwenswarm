---
id: S_04_workspace-secrets
title: 发布密钥与 MCP 凭据存储契约
type: S
author: kdgmpw
author_email: lishuqi4@huawei.com
modules: [jiuwenswarm/common, jiuwenswarm/server/runtime/marketplace, jiuwenswarm/server/runtime/mcp]
files: [jiuwenswarm/common/workspace_secrets.py, jiuwenswarm/server/runtime/marketplace/asset_publish_api.py, jiuwenswarm/server/runtime/mcp/credential.py, jiuwenswarm/server/runtime/mcp/marketplace.py]
---

# 发布密钥与 MCP 凭据存储契约

## 存储边界

WorkspaceSecret 按用途和工作区文件的规范路径确定记录，禁止按外部传入的引用选择记录。Linux 和 macOS 使用 openjiuwen-security Vault，Windows 使用当前用户 DPAPI。默认目录为数据根下的 security-gateway/vault，可用 JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR 覆盖。写入后校验回读值，才原子替换工作区文件。不得回退到明文写入。

## 发布密钥

AssetPublishAPI 初始化时在记录锁内迁移 scope.key。保留原 32 字节 HMAC 密钥，独立存储中使用 Base64 编码。引用文件丢失时优先恢复已有记录。引用不匹配、记录不可读、已有引用找不到记录或密钥长度异常时返回 INVALID_STATE，禁止轮换。首次创建使用系统随机源。

## MCP 凭据

CredentialStore 按连接器将整个字符串字典存入受保护记录，JSON 文件仅保存引用字符串。首次读写迁移旧明文字典和 v1 加密文件。旧密钥派生仅用于解密迁移。读失败返回空字典且不改动原文件，写入必须重新在锁内读取并在失败时报告错误，禁止以空字典覆盖异常记录；仅当旧 v1 信封无法解密（密钥失配或损坏，已无可恢复数据）时允许写入覆盖，引用失配与记录缺失保持拒绝写入。删除按本地路径确定目标，先删除引用文件再清理受保护记录，引用删除失败时保留记录供重试。Hub 卸载也通过该接口清理。

POSIX 下通过 Vault 的 mkdir_all_secure 以 0700 创建缺失的目录层级，保留已有目录权限。旧凭据已读出但迁移写入失败时，本次仍返回已读凭据，下次访问重试迁移。Hub 卸载先清理凭据，清理失败时保留连接、技能和安装状态供重试。
