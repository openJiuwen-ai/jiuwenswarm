# Enclio 沙箱引擎测试

本目录只验证 `LiteSandboxEngine` 及其策略、挂载、代理、执行和清理行为。
无需启动 Swarm、Jiuwenbox 服务或配置模型。以下命令均从仓库的 `jiuwenbox/` 目录执行。

## 安装

使用 Python 3.11 及以上版本：

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

## 基础测试

```sh
python -m pytest -c tests/enclio/pytest.ini tests/enclio
```

配置文件提供源码路径和异步测试设置，无需另外设置 `PYTHONPATH`。
默认运行当前平台支持的策略、协议、挂载、状态与取消清理单测，以及本地回环 HTTP 测试。
不需要公网、root 或 cgroup 配额；允许本地回环监听即可。
真实 Linux 沙箱测试会明确跳过；`special` 专项环境测试默认不参与运行。
保留的共享辅助文件是测试依赖，请随测试一起同步。

## Linux 功能测试

Debian/Ubuntu 可先安装以下系统依赖：

```sh
sudo apt-get install bubblewrap libseccomp2 curl
```

需要可用的 user/PID/network namespace、pidfd 和匹配本机架构的 seccomp。
沙箱内使用 `/usr/bin/python3`，宿主测试使用已激活的虚拟环境。
可先检查当前账号是否能创建 namespace：

```sh
/usr/bin/bwrap --unshare-user --unshare-pid --unshare-net \
  --ro-bind / / --proc /proc --dev /dev -- /bin/true
```

然后执行：

```sh
JIUWENBOX_LITE_E2E=1 python -m pytest -c tests/enclio/pytest.ini tests/enclio
```

这条命令启用真实引擎执行；公网、配额、root 观察和专项环境用例仍按条件跳过。
设置环境变量不会自动准备环境；Linux 功能测试通过不能用其他平台的单测结果代替。

## 可选验证条件

| 条件 | 用途 |
|---|---|
| `JIUWENBOX_LITE_PUBLIC=1` | 公网代理，需要访问 `example.com:80/443` |
| `JIUWENBOX_LITE_RESOURCE_TESTS=1` | 配额验证，需要隔离且可写的 cgroup 管理视图，通常为 v2 |
| root 观察权限 | 独立读取 `/proc`，确认后代进程、socket、namespace 和 cgroup 清理 |
| `JIUWENBOX_QUALITY_EVIDENCE` | 独立观察记录输出目录，默认使用测试临时目录 |
| `JIUWENBOX_LITE_PRIVILEGE_FIXTURES` | 包含 root 所有的 `setuid-python` 和 `filecap-python` 的专用夹具目录 |
| `JIUWENBOX_LITE_ENOSPC_PATH` | 用于磁盘满验证的专用小容量文件系统目录 |
| `JIUWENBOX_LITE_EXPECT_MAPPING_DENIED=1` | UID 0 且外层 capabilities 全空的专用映射拒绝环境 |

完整策略组合测试需要同时开启 E2E、公网和资源条件。
资源和提权夹具应在专用测试环境准备，本目录不提供修改宿主挂载或绑定固定账号的脚本。

`test_functional_environments.py` 是标记为 `special` 的专项测试，额外需要以下部署：

- `JIUWENBOX_LITE_DOCKER=1`：实际 Docker 容器。
- `JIUWENBOX_LITE_FOREIGN_ELF`：可由本机兼容 ABI 原生执行的静态探针，不能通过 QEMU 模拟。
- `JIUWENBOX_LITE_ORIGIN_MANIFEST`：受控公网 HTTP 源站配置；服务实现见 `functional_origin.py`，支持重定向、上传和请求事件查询。
- cgroup v1 测试：已挂载并可写的 v1 controllers，以及资源开关和独立观察权限。

准备好对应环境后显式选择，未满足其他条件的用例仍会跳过：

```sh
JIUWENBOX_LITE_E2E=1 python -m pytest -c tests/enclio/pytest.ini tests/enclio -m special
```

## 定向运行与报告

```sh
python -m pytest -c tests/enclio/pytest.ini tests/enclio/test_engine_cancellation.py
python -m pytest -c tests/enclio/pytest.ini tests/enclio --junitxml=/tmp/enclio-results.xml
```

默认显示跳过原因。跳过不代表通过；报告使用 pytest 标准输出或 JUnit XML。
