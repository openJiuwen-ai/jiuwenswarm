# 运行环境

框架要求以 [`scripts/local_ut/README.md`](../../../../scripts/local_ut/README.md) 为准，这里只写循环中常遇到的问题。

## 认可镜像缺失

门禁只认 `policy.json` 中登记的 image ID。用 `docker build` 重新构建会得到不同的 ID，**不能**替代认可镜像。处理方式二选一，都需要用户参与：

1. 从已有该镜像的机器执行 `docker save`，在本机 `docker load`。
2. 由维护者重新构建、更新 `policy.json`，经 PR 评审合入，并同步更新 CI 的受保护策略。

不得为了通过而自行重新生成策略。等待期间可构建诊断镜像继续定位和修复：

```bash
docker build -t swarm-ut-runner:diagnostic scripts/local_ut
python "$UT" run --scope affected --image swarm-ut-runner:diagnostic
```

`--image` 适用于所有范围，包括 `full`，但永远不会生成证明。拿到认可镜像后，仍须用它完整跑一遍。

## 内存不足

全量需要 7 GiB 可用内存。框架只检查 Docker 总内存，`check` 还会扣除其他运行中容器的占用，因为它们会让全量中途 OOM。列出占用最多的容器，由用户决定是否停止或调高 Docker Desktop 内存。

日志末尾的 `memory.events` 中 `oom_kill` 增加，即可确认 OOM。

## 磁盘与缓存

uv 下载缓存保存在 `swarm-ut-uv-cache` 卷中，首次运行较慢。缓存预热后可设置 `UT_INSTALL_OFFLINE=1` 避免网络波动。空间不足时只清理确认属于本任务的数据，不使用全局 prune。
