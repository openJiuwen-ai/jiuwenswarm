---
id: B_20261228_1226_bundle-member-choices
title: 组合包切回已安装版本后成员没有恢复
type: B
author: "lizhiyuan"
author_email: "lizhiyuan65@huawei.com"
modules: [extension-runtime]
files:
  - jiuwenswarm/extensions_v2/management/adapter.py
  - jiuwenswarm/extensions_v2/management/containers.py
  - jiuwenswarm/extensions_v2/management/registry.py
  - tests/unit_tests/extensions_v2/management/test_containers.py
  - jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md
designs: []
design_note: 沿用 S_02 对已安装版本和冲突选择的约定，修正版本切换和回执处理。
---

# 组合包切回已安装版本后成员没有恢复

## 现象与影响

[Swarm #9056](https://gitcode.com/openJiuwen/jiuwenswarm/issues/9056) 中，组合包关闭再开启后部分成员没有恢复。安装新版再选回旧版时，旧版所有成员都可能仍处于关闭状态，调用方却收到了成功回执。

## 根因与修复

S_02 规定切回已安装的版本时直接使用本地副本。原先退出旧版时同时清除了成员开关，重新加载又对跳过的成员返回成功。已迁移工作区现在保留每个版本的成员选择，按实际加载结果生成回执。目标成员全关时保留当前运行版本，明确请求启用时返回组合包级失败。

已安装版本加载失败时恢复原记录并保留文件。预检阶段记录来源是否允许清理，避免冲突处理后的临时副本使已安装版本被当成失败的新包删除。新上传版本仍按原有失败流程清理。

Gateway 同步时会清理未激活且不处于等待状态的组合包成员。Swarm 现在先将目标版本标为当前版本，再把等待状态更新为实际加载结果，避免 Gateway 在两次写入之间清掉刚加载的成员。

处理上传组合包的依赖冲突后，原先只收集成功加载的成员。若用户关闭了最后一个成员，冲突已解决，调用方却收不到安装失败的回执。直接安装和冲突恢复现在共用判断，只为全关且没有成员回执的组合包补一条安装失败回执。混合安装时保留同批成功回执，已生效的插件仍能触发刷新。

## 回归与边界

在开发版和 0.2.12 的隔离实例上，安装同时包含 AgentServer 和 Gateway 成员的组合包。关闭再开启、升级到三个成员、切回旧版后，运行中的成员数依次为 0、2、3、2。切回后立刻查询一次，3 秒后再次查询，两次结果一致。定向测试覆盖主动禁用成员、全关、直接切回失败以及经冲突暂存再失败。

切换版本的回归测试在激活前调用 Gateway 清理逻辑。原来的写入顺序会使旧版显示为部分启用。调整后，Gateway 能识别出正在激活的版本并保留成员。历史记录无法区分用户主动关闭和旧逻辑误关的成员，升级时保留已有开关。

开发版通过插件管理接口复测了路径安装的普通冲突和 ZIP 导入的循环依赖。修复前两种场景都缺少 `reports`。修复后，成员全关时保留安装副本并返回一条组合包级失败回执。仍有可用成员时不会误报全关，同批另一个插件成功安装时会触发一次刷新。
