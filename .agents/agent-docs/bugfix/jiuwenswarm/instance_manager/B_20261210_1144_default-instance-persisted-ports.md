---
id: B_20261210_1144_default-instance-persisted-ports
type: B
title: default 实例状态只探基组端口不读持久化回退端口，回退启动后 --status 误报 stopped、--stop 空转
author: gunner_heart
author_email: gunner_heart@163.com

date: 2026-12-10
designs: []
design_note: 按后端模块检视第一轮 IM-H1（唯一高危）执行，无新增设计文档。
modules:
  - jiuwenswarm/instance_manager
files:
  - jiuwenswarm/instance_manager/config.py
  - jiuwenswarm/instance_manager/status.py
  - jiuwenswarm/instance_manager/__init__.py
  - jiuwenswarm/start_services.py
  - tests/unit_tests/test_instance_manager.py
---

# default 实例状态不读持久化回退端口，status 误报、stop 空转

## 现象与影响

default 实例（workspace 在数据根）启动时若基组端口被占，`find_available_ports` 回退到备用端口组，`_sync_default_env_ports` 把实际使用的端口写进 `<数据根>/config/.env`（无前缀键 `AGENT_SERVER_PORT`/`WEB_PORT`/`GATEWAY_PORT`/`FRONTEND_PORT`/`OFFICE_TLS_PORT`，子进程经 `load_dotenv` 消费）。此后所有在真实启动进程之外查询 default 实例的路径——`jiuwenswarm-start --status`、`--stop`、`list_all_instances`（`init_workspace` 亦消费）——只用 `compute_auto_port(pt, 0)` 基组公式（仅受 `JIUWENSWARM_<TYPE>_PORT` 显式覆盖）构造端口集并探测：

- `--status`：实际服务在回退组上跑，基组端口空闲 → 误报 stopped；
- `--stop`：synthetic config 仍按基组构造，`terminate_service_tree(status.pid=None)` 后 `_stop_owned_listeners`/`_ports_are_clear` 都按基组找监听者 → 空转且报告"已停止"，真实服务继续跑（旧套孤儿）；
- 再 `start`：基组扫描判定可用 → 直接用基组再起一套 → 双实例并存。

键名不通是根因：持久化侧写 `GATEWAY_PORT`（`PORT_ENV_NAMES` 的 value），查询侧只认 `JIUWENSWARM_GATEWAY_PORT`（`PORT_ENV_OVERRIDES` 的键），两侧永不交汇。

## 关联设计与当前契约

实例管理契约：index 0 保留给 default 实例，端口 = 基组公式 + `JIUWENSWARM_<TYPE>_PORT` 显式覆盖；启动端口冲突时按 index 步进扫描回退，回退结果必须持久化（default 写 `<数据根>/config/.env`，named 实例写 instances.yaml + bootstrap .env），否则子进程按旧端口 bind 崩溃（`_resolve_ports_with_fallback` 对持久化失败硬失败）。本次修复不改变持久化契约与回退算法，只让启动事实之外的查询方消费已持久化的启动记录。

## 根因与修复决策

根因：default 实例的启动事实（实际端口）写入 .env 后，只有真实启动链路（`app.py` 的 `load_dotenv` + 子进程）读它；`get_default_instance_status` 与 `InstanceCommand.validate_and_load` 的 synthetic config 各自独立按基组公式计算端口，没有任何一处读回持久化记录。

修复决策：config.py 新增两个函数，`PORT_ENV_NAMES` 读写两侧与键表对齐到同一位置：

- `load_persisted_env_ports(env_path)`：逐行解析 .env 中 `PORT_ENV_NAMES` value 侧的键（`GATEWAY_PORT` 等），反查回 port_type；值必须为 1–65535 的整数，坏行跳过不打断启动；解析与 `_upsert_env_ports` 的写入格式对称。
- `default_instance_ports(env_path=None)`：基组公式 + 持久化端口覆盖，一步得出 default 实例的"应探测端口集"。

消费端两处收拢到同一事实来源：`get_default_instance_status` 改用 `default_instance_ports()`（无参，标准 `common.paths.get_env_file()`）；`validate_and_load` 的 default 分支改为 `ports=dict(self.status.ports)`——synthetic config 直接复用 status 探测用的端口集，消除两条独立解析路径再次漂移的可能。探测顺序语义不变：PID 文件优先，其后按端口集探测（.env 覆盖后的端口集先于基组公式命中），无 .env 时与历史行为逐位一致。

备选方案"在 status/stop 里各自读 .env"被否：三处消费方（status、synthetic config、未来新增）各自解析会重演键名漂移，单一函数 + config 复用 status 端口集是防漂移的收口形态。

## 检视修正：启动期望与探测/清理语义分离

首轮检视（PR ！12144，mulderlover 与 atomgit 两轮一致）指出初版把「探测语义」扩散到了「启动期望语义」：`validate_and_load` 复用 `status.ports`（基组 + .env 覆盖）后，`_run` 无冲突分支的 `_sync_default_env_ports(cmd.config.ports)` 把上次回退端口原样写回，「恢复 index-0 默认」的残留清理被绕过——default 一旦回退过就永久停在回退组；且 .env 持久化值覆盖了显式 `JIUWENSWARM_<TYPE>_PORT` pin（操作者权威意图被历史记录压过）。

修正后的语义分离（当前契约）：

- **启动期望**（`validate_and_load` default 分支）：回到基组公式 `{pt: compute_auto_port(pt, 0)}`（显式 pin 经 `_resolved_base_port` 生效）。`_run` 全链恢复原契约：冲突检测探基组、无冲突时把基组写回 .env 清残留、`_start_process` 注入子进程。回退组端口只是历史事实，不是启动期望。
- **status 探测**（`get_default_instance_status`）：端口集 = .env 记录 ∪ 基组公式（主三端口类型），两者都探——pin 变更或基组孤儿不漏报。报告的 `ports` 字段保持覆盖语义（记录优先）。
- **stop 清理面**（`do_stop_instance` default 分支）：`_default_env_port_extras()` 取 .env 记录端口中基组公式没有的值（对公式做差，不依赖调用方 config），经 `stop_instance_process(..., extra_ports=...)` 并入 `_listener_pids`/`_ports_are_clear`/`_stop_owned_listeners` 的探测与确认集；归属校验（`_listener_matches_instance`）逐个把关，非本实例监听者永不 signal。named 实例 stop 不带 extra。
- **回退选组避撞**（`collect_all_ports`）：default 段从基组公式改为 `default_instance_ports().values()`——default 实际跑在回退组时，命名实例的 fallback 选组与 `init_workspace` 建实例不再撞上 default 的真实监听端口。
- **解析容错**（`load_persisted_env_ports`）：非 UTF-8 的 .env 按"无记录"处理（`except (OSError, UnicodeDecodeError)`），不打断 `--status/--stop/--list`。

读侧 `get_env_file` 的 patch 缝：`do_stop_instance`/`validate_and_load` 经本模块命名空间 `get_env_file`（既有测试的 patch 点），status 探测经 `common.paths.get_env_file`（新用例 patch 点），两条路径与各自既有测试隔离约定一致。

## 回归证据与适用范围

- 新增用例（红绿双向，红证 = stash 四个源文件打基线）：①解析用例（合法键覆盖、非法值/越界/未知键跳过、缺文件返空、非 UTF-8 按无记录处理——基线无函数或抛 UnicodeDecodeError 为伴随红）；②行为红——.env 记录端口真实监听时 status 报 running（基线误报 stopped）、status 探测集含基组公式（.env 端口空闲而基组有监听时基线漏报）、`_default_env_port_extras` 覆盖记录端口/无记录空集/与公式重合不重复、`_listener_pids(extra_ports=...)` 并入额外端口、启动期望恢复基组公式（初版实现上 config.ports=回退组为红）；③历史行为守卫——无 .env 时端口集逐位等于基组公式（基线即绿）。
- 运行时复现（同一时序基线/修复各跑一遍）：基线 `stopped`、探测端口 19001；修复 `running`、PID 命中真实监听进程、探测端口 = .env 记录值。
- 回归：`tests/unit_tests/test_instance_manager.py` 全文件与消费方 `test_debug_launcher`/`test_desktop_port_resolve`/`test_root_regressions`/`test_desktop_startup_diagnostics` 在改动前后同口径跑通（上游既有失败 stash 复核基线同红，与本改动无关）。
- 适用范围：`<数据根>/config/.env` 存在端口键时，status/stop 的探测与清理面扩展到 .env 记录端口（启动期望始终是基组公式，无 .env 或有 .env 均不变）；`collect_all_ports` 在 default 的 .env 有记录且与基组不同时，回退选组会额外避开记录端口。命名实例（instances.yaml/bootstrap .env）路径不受影响——其端口本就从 yaml 读取。
