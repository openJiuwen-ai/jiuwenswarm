# 运行环境

框架要求以 [`scripts/local_ut/README.md`](../../../../scripts/local_ut/README.md) 为准，这里只写循环中常遇到的问题。

## 测试镜像

镜像由 [`assets/Dockerfile`](../assets/Dockerfile) 在本机构建，不需要下载或申请。首次 `run` 自动构建，之后一直复用；标签 `swarm-ut-runner:<摘要>` 取自 Dockerfile 内容，文件变化后自动构建新镜像。

证明记录 Dockerfile 摘要，CI 核对它与 `policy.json` 一致。手工 `docker build` 的镜像没有写入摘要，无法签发证明，请让脚本构建。

构建失败多为网络问题：基础镜像来自 Docker Hub，系统包来自 deb.debian.org，uv 来自 PyPI。可为 Docker 配置镜像加速或代理后重试；不要为此修改 Dockerfile，否则与策略不一致。

需要重建时删除该标签后重新运行：`docker image rm swarm-ut-runner:<摘要>`。

## 修改 Dockerfile

环境确实需要调整时，更新策略并随同一个 PR 提交评审，合入后生效。该 PR 由 CI 运行全量 UT，不能用证明放行：

```bash
python scripts/local_ut/proof.py policy \
  --dockerfile .agents/skills/local-ut/assets/Dockerfile \
  --output scripts/local_ut/policy.json
```

## 内存不足

全量需要 7 GiB 可用内存。框架只检查 Docker 总内存，`check` 还会扣除其他运行中容器的占用，因为它们会让全量中途 OOM。列出占用最多的容器，由用户决定是否停止或调高 Docker Desktop 内存。

日志末尾的 `memory.events` 中 `oom_kill` 增加，即可确认 OOM。

## 磁盘与缓存

uv 下载缓存保存在 `swarm-ut-uv-cache` 卷中，首次运行较慢。缓存预热后可设置 `UT_INSTALL_OFFLINE=1` 避免网络波动。空间不足时只清理确认属于本任务的数据，不使用全局 prune。
