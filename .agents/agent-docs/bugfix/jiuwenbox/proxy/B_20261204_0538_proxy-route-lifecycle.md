---
id: B_20261204_0538_proxy-route-lifecycle
title: 修复推理隐私代理路由生命周期（删除、删除最后路由、更新、停止与监听关停）
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenbox/src/jiuwenbox/proxy
files:
  - jiuwenbox/src/jiuwenbox/proxy/inference_privacy_proxy_manager.py
  - jiuwenbox/src/jiuwenbox/proxy/inference_privacy_proxy.py
  - jiuwenbox/tests/unit/test_proxy_manager_delete_clears_route_state.py
  - jiuwenbox/tests/unit/test_proxy_manager_readd_after_last_delete.py
  - jiuwenbox/tests/unit/test_proxy_manager_update_keeps_routes.py
  - jiuwenbox/tests/unit/test_inference_privacy_proxy_stop.py
designs: []
design_note: 针对 InferencePrivacyProxyManager 路由增删改停与 InferencePrivacyProxy 监听关停的一组缺陷修复，不修改 REST 接口与路由状态语义，未配置代理时仍返回 503。
---

# 修复推理隐私代理路由生命周期（删除、删除最后路由、更新、停止与监听关停）

本文合并 N5-01、N5-02、N5-04 三个缺陷及检视中发现的同类问题，统一在一个 PR 中修复。

## 现象

1. **删除路由残留启用状态（N5-01）**：删除一条 running 路由后，其 prefix 仍在运行中监听的启用集合里，`route_states` 中仍为 RUNNING。用同一 prefix 重建时，接口报告 `stopped`，但请求已被转发到新 target 并注入新 api_key；其余路由全部 stop 后，因已删路由仍计为 RUNNING，全局监听不会停止（删除唯一 running 路由、其余为 stopped 时同样如此）。
2. **删除最后一条路由后无法再添加路由（N5-02）**：policy 启用代理（`listen_port > 0`）时删除唯一路由，此后 `POST/GET /api/v1/proxies` 恒返回 `503 Proxy service is not started`，只能重启服务恢复；policy 启用代理但没有有效路由（未配置或全部因配置错误被跳过）时同样恒为 503。
3. **更新路由后所有路由 404（N5-04）**：运行中 `PUT /api/v1/proxies/{name}` 返回 200、所有路由仍报告 `running`，但所有请求（包括未被更新的路由）都返回 404。
4. **监听关停与已建立连接**：代理在首个请求匹配路由、连上游后即为原始字节隧道，监听关停时不处理这些连接。Python 3.12+ 上，存在空闲 keep-alive 客户端（httpx / openai SDK 连接池）或流式响应时，`stop_proxy`、`update_proxy`、删除最后一条路由持 manager 锁一直挂起，期间所有代理管理接口被阻塞；Python 3.11 上 `Server.wait_closed()` 立即返回，不会挂起，但已建立的隧道在监听停止后仍继续转发。
5. **复用连接仍到达旧路由**：更新路由、删除后重建同一 prefix、或 stop 一条路由（监听仍为其它路由运行）后，客户端复用连接池中已建立的连接时，后续请求仍发往旧 upstream、带旧 key 与旧 TLS 策略；按 prefix 缓存的 TLS 上下文也会被重建的路由复用。

## 根因

- `inference_privacy_proxy_manager.py` 的 `delete_proxy` 只从 `config.routes` 移除路由：未对共享同一 `config` 的运行中监听 `disable_route()`，未清理 `route_states`，未处理该路由的 TLS 缓存与已建立连接，也未在无启用路由时停止监听；路由清空时 `del self._proxies["default"]`，policy 的 listen_host/listen_port 随之丢失（policy 只在启动时由 `load_from_policy` 读取一次），`load_from_policy` 在无有效路由时也不创建实例，而 `server/routes/proxy.py` 的 `_require_proxy_service()` 以该实例是否存在判断服务是否启动。
- `update_proxy` 在运行中停止并重建 `InferencePrivacyProxy`，新实例的启用集合为空，且没有按 `route_states` 重新启用；重启整个监听也波及其它路由。
- `stop_proxy` 只把路由从启用集合移除，只影响新连接，不处理该路由已建立的隧道。
- `InferencePrivacyProxy.stop()` 关闭监听后 await `Server.wait_closed()`，不处理已建立的连接：Python 3.12+ 上它等待所有连接处理协程结束，而处理协程要等客户端 EOF，因此挂起；Python 3.11 上它立即返回，已建立的隧道继续转发。

## 修复决策

**manager（`inference_privacy_proxy_manager.py`）**

- `delete_proxy`：移除路由后，对运行中监听 `disable_route()` 并调用 `reset_route()`（丢弃该 prefix 的 TLS 缓存、关闭该路由已建立的连接），`route_states.pop(name)`；若此后监听上已无启用路由，按 `stop_proxy` 的方式停止监听（`proxy=None`、`state=STOPPED`、`started_at=None`，停止异常仅记录 warning），剩余路由保持 stopped；若路由已清空，不再删除全局实例，只清空 `route_states` 并复位 `state` / `started_at` / `error_message`，保留 listen_host/listen_port，之后可通过 API 添加并启动路由。
- `load_from_policy`：policy 启用代理但没有有效路由时，创建空的、stopped 的全局实例；未配置代理（无 policy 或 `listen_port <= 0`）时仍不创建实例，管理接口仍返回 503。
- `update_proxy`：不再停止或重建监听，改为原地替换 `config.routes[idx]`（运行中的监听共享该 config，每个新连接重新匹配路由），并调用 `reset_route()`。`update_proxy` 按原约定保留旧 `path_prefix`、不修改 listen_host/listen_port，因此启用集合无需调整（running 保持启用，stopped 保持禁用），也不存在需要重启监听的更新，重启分支及其 `ERROR` 路径一并删除。
- `stop_proxy`：`disable_route()` 之后同样调用 `reset_route()`，关闭该路由已建立的连接并丢弃其 TLS 缓存；监听仍为其它路由运行时其它连接不受影响，监听因无启用路由而停止时由有界关停关闭全部连接。

**代理实例（`inference_privacy_proxy.py`）**

- 手动跟踪连接（Python 3.11 无 `Server.close_clients` / `abort_clients`）：处理协程登记自身任务与客户端/上游 writer，并按连接记录其匹配的 prefix，结束时注销，同时关闭上游 writer（此前从不关闭）。
- `stop()`：关闭监听 socket，对所有连接 `transport.abort()`，以 `STOP_DRAIN_TIMEOUT_SECONDS`（1 秒）为上限等待处理协程与 `Server.wait_closed()`，仍未结束的取消后再等一次，因此总是有限时间返回；manager 仍在锁内 await `stop()`，未新增锁或锁嵌套。
- 监听停止后才开始运行的处理协程直接 abort 并 close writer，不处理请求。
- 新增 `reset_route(path_prefix)`：丢弃该 prefix 的 TLS 上下文，并 abort + close 精确匹配该 prefix 的已建立连接的客户端与上游 writer（`/a` 不影响 `/ab`），其它路由不受影响；若重置发生在连接正在连上游期间，连上后发现客户端已关闭则不再向旧 upstream 发送请求。

## 行为变化

- stop 最后一条启用路由、删除后无启用路由（含删除最后一条路由）以及服务退出时，监听停止并立即中断经该监听仍在进行的请求，包括流式响应。此前在 Python 3.12+ 上这些连接会保持到客户端断开，同时阻塞停止操作与其它管理接口；在 Python 3.11 上则在监听停止后继续转发。
- 更新、删除或 stop 某条路由时，只关闭**该路由自己**已建立的连接（包括进行中的请求与空闲 keep-alive 连接），客户端需重新建连；其它路由（包括 prefix 互为前缀的路由）的连接及其进行中的请求不受影响，更新不再重启监听。
- 删除唯一 running 路由（其余为 stopped）后监听停止，与 `stop_proxy` 一致；再 start 任一路由即重新起监听。

## 验证

- 单元测试（`jiuwenbox/tests/unit/`，共 41 项）：
  - `test_proxy_manager_delete_clears_route_state.py`：同名重建在 start 前 404 且上游无请求；删除后 stop 其余路由监听停止；删除唯一 running 路由后监听停止、状态与 `stop_proxy` 一致、可再 start；未启动时删除；空闲长连接下删除及时返回；删除并重建同一 prefix 后复用的 keep-alive 连接不再到达旧 upstream、其它路由连接不受影响、新连接走新 upstream 与新 key；删除丢弃该路由的 TLS 缓存且不影响其它路由；stop 一条路由（监听仍运行）后其复用连接不再转发、其它路由连接不受影响；`/a` 与 `/ab` 同时运行时对 `/a` 的更新、删除、stop 只关闭 `/a` 的连接。
  - `test_proxy_manager_readd_after_last_delete.py`：删除最后路由后可再添加并在原端口转发；REST 下 DELETE 后 GET 200、POST 201；未配置代理 503；policy 无有效路由时 POST 201；`stop_proxy` / 删除最后路由在空闲长连接与流式响应下 2 秒内返回、旧连接被切断且可同端口重启；`update_proxy` 在相同条件下 2 秒内返回。
  - `test_proxy_manager_update_keeps_routes.py`：更新后 running 路由均转发、stopped 路由仍 404；`/other` 的流式响应在 PUT `/openai` 期间完整结束且监听不重启；TLS 缓存重建；保留原 prefix；同一 keep-alive 连接跨 PUT 不再到达旧 upstream；被更新路由的进行中流被中断；连上游期间更新不发往旧 upstream。
  - `test_inference_privacy_proxy_stop.py`：空闲长连接与流式隧道下 `stop()` 2 秒内返回并切断上游；卡住的处理协程由取消兜底；停止后才运行的处理协程 abort 并 close writer；启动失败后 `stop()` 正常返回；停止后同端口重启。
- 在 96e734d91 上 35 项失败，在本分支上全部通过；修改行与分支覆盖 100%（DIFFCOV_BASE=96e734d91）；`-X dev -W error::ResourceWarning` 下上述代理测试全部通过，无 ResourceWarning。
- `jiuwenbox/tests/unit` 全量仅 `test_runtime_output.py` 一项既有失败（96e734d91 上同样失败）；`jiuwenbox/tests/integration/test_inference_privacy_proxy.py` 与 `test_jiuwenbox_proxy_basic_e2e.py` 在本地（无 jiuwenbox 服务）结果与 96e734d91 一致；N5-01 / N5-02 / N5-04 三个 spike 均退出 0。
- 未涉及 system prompt、企业版、前端、Windows 与 REST 协议。
