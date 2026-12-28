#!/usr/bin/env bash
set -euo >/dev/null 2>&1

# gateway 就绪检查最大重试次数（服务健康检查与部署前端口检查共用）
GATEWAY_MAX_RETRY=15

# gateway 进程的 fd 上限。systemd 默认只给软限制 1024，实例上百后新连接报
# [Errno 24] Too many open files；与 etcd / redis 单元的取值保持一致。
GATEWAY_NOFILE_LIMIT=65536

gateway_workspace_dir() {
    local instance_name="${DEPLOY_VARS["JIUWENSWARM_INSTANCE_NAME"]:-}"
    if [ -n "${instance_name}" ]; then
        echo "/root/.jiuwenswarm-instances/${instance_name}"
    else
        echo "/root/.jiuwenswarm"
    fi
}

gateway_get_config_dir() {
    local workspace config_root override
    workspace=$(gateway_workspace_dir)
    config_root="${workspace}/${1:-config}"
    override="${DEPLOY_VARS["JIUWENSWARM_GATEWAY_CONFIG_DIR"]:-${JIUWENSWARM_GATEWAY_CONFIG_DIR:-}}"
    if [ -n "${override}" ]; then
        case "${override}" in
            /*) echo "${override%/}" ;;
            *)  echo "${config_root}/${override%/}" ;;
        esac
    else
        echo "${config_root}"
    fi
}

# Gateway 配置模板来源，优先级：
# 1. 显式 GATEWAY_CONFIG_TEMPLATE_FILE（部署机或目标机上的文件），找不到直接报错；
# 2. 目标机已安装 agent-gateway 包内的 resources/config.agentos.yaml，
#    Gateway 配置项以 agent-gateway 仓为准，新增键不需要再改部署模板；
# 3. 随部署脚本提供的模板（兜底，可能缺少 agent-gateway 新增的键）。
gateway_get_template_file() {
    local host="$1"
    local explicit="${DEPLOY_VARS["GATEWAY_CONFIG_TEMPLATE_FILE"]:-${GATEWAY_CONFIG_TEMPLATE_FILE:-}}"
    local py="python${DEPLOY_VARS["PYTHON_VERSION"]:-3.11}"
    local path status=0

    if [ -n "${explicit}" ]; then
        if [ -f "${explicit}" ]; then
            echo "${explicit}"
            return 0
        fi
        exec_on_host "${host}" "test -f '${explicit}'" >/dev/null 2>&1 || status=$?
        case "${status}" in
            0) printf '%s\n' "${explicit}" ;;
            1) echo "Gateway template not found on ${host}: ${explicit}" >&2 ;;
            *) echo "Failed to check Gateway template on ${host} (exit ${status}): ${explicit}" >&2 ;;
        esac
        return "${status}"
    fi

    # 诊断信息必须走 stderr：本函数在 $(...) 中调用，stdout 只允许输出路径。
    # python 只在模板文件存在时输出路径；exit 1 表示包未安装或包内没有该模板。
    # 子 shell 内取 PIPESTATUS[0] 传出 exec_on_host 的退出码，避免管道吞掉
    # SSH/远程执行失败（同 gateway_check_jiuwenswarm_home 的写法）。
    path=$(
        exec_on_host "${host}" \
            "${py} -c 'import agent_gateway, pathlib, sys; p = pathlib.Path(agent_gateway.__file__).resolve().parent / \"resources\" / \"config.agentos.yaml\"; print(p) if p.is_file() else sys.exit(1)'" \
            2>/dev/null | tr -d '\r' | tail -n 1
        exit "${PIPESTATUS[0]}"
    ) || status=$?
    case "${status}" in
        0|1) ;;
        *)
            echo "Failed to check agent-gateway package template on ${host} (exit ${status})" >&2
            return "${status}"
            ;;
    esac
    # 路径可能在目标机上，本地不校验存在性，由 gateway_gen_config 统一拉回本地渲染。
    if [ -n "${path}" ]; then
        echo "${path}"
        return 0
    fi

    if [ -f "${GATEWAY_CONFIG_TEMPLATE_FALLBACK}" ]; then
        warning "agent-gateway package template not found on ${host} (package missing or no resources/config.agentos.yaml); falling back to ${GATEWAY_CONFIG_TEMPLATE_FALLBACK} (keys added in agent-gateway may be missing)" >&2
        echo "${GATEWAY_CONFIG_TEMPLATE_FALLBACK}"
        return 0
    fi

    echo "AgentOS Gateway template not found on ${host}. Install agent-gateway or set GATEWAY_CONFIG_TEMPLATE_FILE." >&2
    return 1
}

# ADX 部署固定使用 /root；若目标机 JIUWENSWARM_HOME（或 $HOME）不是 /root 则提示，
# 调用方应强制以 JIUWENSWARM_HOME=/root 覆盖拉起。
gateway_check_jiuwenswarm_home() {
    local host="$1"
    local effective_home
    # 脚本顶层是 set -euo（-o 无参数被静默忽略），无 pipefail；管道退出码由 tr 决定。
    # 必须在 $() 子 shell 内读 PIPESTATUS[0] 再 exit，才能把 exec_on_host 失败传出。
    # 父 shell 在 $(cmd1|cmd2) 之后的 PIPESTATUS[0] 只是子 shell 整体状态，拿不到 cmd1。
    effective_home=$(
        exec_on_host "${host}" 'printf %s "${JIUWENSWARM_HOME:-$HOME}"' | tr -d '\r'
        exit "${PIPESTATUS[0]}"
    ) || {
        warning "Failed to read JIUWENSWARM_HOME from ${host}"
        return 1
    }
    if [ -z "${effective_home}" ]; then
        effective_home="/root"
    fi
    # 去掉末尾 /
    effective_home="${effective_home%/}"

    if [ "${effective_home}" != "/root" ]; then
        warning "JIUWENSWARM_HOME on ${host} is '${effective_home}', expected '/root'. Forcing overwrite under /root."
        return 1
    fi
    return 0
}

gateway_compute_extension_dirs() {
    if [ -n "${DEPLOY_VARS["EXTENSION_DIRS"]:-}" ]; then
        info "EXTENSION_DIRS already set: ${DEPLOY_VARS["EXTENSION_DIRS"]}"
        return 0
    fi

    local master_host
    master_host=$(get_local_ip)
    local python_version="${DEPLOY_VARS["PYTHON_VERSION"]}"
    local gateway_location=""
    gateway_location=$(exec_on_host "${master_host}" "python${python_version} -m pip show agent-gateway 2>/dev/null | grep -i '^Location:' | awk '{print \$2}'" | tr -d '\r') || true
    if [ -n "${gateway_location}" ]; then
        DEPLOY_VARS["EXTENSION_DIRS"]="${gateway_location}/agent_gateway/extensions"
        info "EXTENSION_DIRS inferred from agent-gateway on ${master_host}: ${DEPLOY_VARS["EXTENSION_DIRS"]}"
    else
        warning "Could not infer EXTENSION_DIRS: agent-gateway not found on ${master_host}. You may set EXTENSION_DIRS in .env.custom manually."
    fi
}

gateway_gen_config() {
    local host="$1"
    gateway_compute_extension_dirs

    local template_file
    if ! template_file=$(gateway_get_template_file "${host}"); then
        error "Failed to locate AgentOS Gateway template on ${host}"
    fi

    # 模板可能在部署机或目标机，统一拉回本地渲染。
    local local_template="${GATEWAY_CONFIG_FILE}.template.$$"
    if [ -f "${template_file}" ]; then
        cp -f "${template_file}" "${local_template}"
    else
        exec_on_host "${host}" "cat '${template_file}'" > "${local_template}" \
            || { rm -f "${local_template}"; error "Failed to read Gateway template from ${host}: ${template_file}"; }
    fi

    info "Generating config-gateway.yaml from template: ${template_file}"
    render_config_template "${local_template}" "${GATEWAY_CONFIG_FILE}" "DEPLOY_VARS"
    rm -f "${local_template}"

    # Placeholders have names; the empty delimiter can appear in comments.
    if grep -Eq '<<[A-Z0-9_]+>>' "${GATEWAY_CONFIG_FILE}"; then
        error "Unresolved <<...>> placeholders remain in ${GATEWAY_CONFIG_FILE}"
    fi

    info "Generating shared Gateway/AgentServer .env from DEPLOY_VARS..."
    # 这些变量必须在进程启动前由 systemd/nohup 注入；写进 .env 后
    # load_dotenv(override=True) 可能用空值覆盖进程环境，导致路径丢失。
    local -a shared_env_excludes=(
        JIUWENSWARM_GATEWAY_CONFIG_DIR
    )
    write_filtered_env_to_file "${SHARED_ENV_FILE}" "DEPLOY_VARS" shared_env_excludes

    local config_dir
    config_dir=$(gateway_get_config_dir)
    info "Gateway config will be deployed to: ${config_dir}/"
    success "Gateway config files generated"
}

# ===== systemd 支持 =====
# 检测目标主机上 systemd 是否可用
gateway_has_systemd() {
    local host="$1"
    exec_on_host "${host}" "command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]" 2>/dev/null
}

# 服务名（多实例时带实例后缀，避免单元冲突）
gateway_service_name() {
    local instance_name="${DEPLOY_VARS["JIUWENSWARM_INSTANCE_NAME"]:-}"
    if [ -n "${instance_name}" ]; then
        echo "jiuwenswarm-gateway-${instance_name}"
    else
        echo "jiuwenswarm-gateway"
    fi
}

# 解析目标主机上的 ingress master 预检脚本路径，结果写入 $2 指定的变量。
# AgentOS 按槽传入 SWARM_SERVICE_PREFLIGHT 时必须直接使用当前槽的脚本，
# 校验失败直接停止，禁止写入或回退到宿主机默认路径；未传入时保持原行为。
gateway_resolve_check_script() {
    local host="$1"
    local result_var="$2"
    local preflight="${SWARM_SERVICE_PREFLIGHT:-}"
    local check_script=""

    if [ -n "${preflight}" ]; then
        case "${preflight}" in
            /*) ;;
            *) error "SWARM_SERVICE_PREFLIGHT must be an absolute path: ${preflight}" ;;
        esac
        # 路径会原样写入 systemd unit 的 ExecStartPre，拒绝空白、控制字符及
        # systemd/远程 shell 会特殊解析的字符，避免生成错误或不可预期的 unit。
        case "${preflight}" in
            *[[:space:]]*|*[[:cntrl:]]*|*[\'\"\\%\$\`]*)
                error "SWARM_SERVICE_PREFLIGHT contains unsupported characters: ${preflight}"
                ;;
        esac
        local preflight_status=0
        exec_on_host "${host}" "test -f '${preflight}'" 2>/dev/null || preflight_status=$?
        if [ "${preflight_status}" -eq 1 ]; then
            error "SWARM_SERVICE_PREFLIGHT is missing on ${host}: ${preflight}"
        elif [ "${preflight_status}" -ne 0 ]; then
            error "Failed to check SWARM_SERVICE_PREFLIGHT on ${host} (exit ${preflight_status}): ${preflight}"
        fi
        preflight_status=0
        exec_on_host "${host}" "test -x '${preflight}'" 2>/dev/null || preflight_status=$?
        if [ "${preflight_status}" -eq 1 ]; then
            error "SWARM_SERVICE_PREFLIGHT is not executable on ${host}: ${preflight}"
        elif [ "${preflight_status}" -ne 0 ]; then
            error "Failed to check SWARM_SERVICE_PREFLIGHT on ${host} (exit ${preflight_status}): ${preflight}"
        fi
        check_script="${preflight}"
    else
        # 原有默认路径与复制流程，未传入时保持默认部署和独立部署的行为。
        check_script="/usr/local/bin/agentos-check-ingress-master"
        if ! exec_on_host "${host}" "test -f '${check_script}'" 2>/dev/null; then
            local check_src="${SCRIPT_DIR}/../check-ingress-master.sh"
            if [ -f "${check_src}" ]; then
                info "Copying check-ingress-master to ${host}:${check_script}..."
                copy_to_host "${host}" "${check_src}" "${check_script}"
                exec_on_host "${host}" "chmod +x '${check_script}'"
                success "Installed ingress master check script on ${host}: ${check_script}"
            else
                warning "check-ingress-master.sh not found at ${check_src}, ExecStartPre will be skipped"
                check_script=""
            fi
        fi
    fi

    printf -v "${result_var}" '%s' "${check_script}"
}

# systemd 模式启动：生成 unit + drop-in（覆盖 User + 环境变量），daemon-reload，restart，健康检查
gateway_start_systemd() {
    local master_host="$1"
    local force_root_home="${2:-0}"
    local instance_name="${DEPLOY_VARS["JIUWENSWARM_INSTANCE_NAME"]:-}"
    local gw_host="${DEPLOY_VARS["GATEWAY_HOST"]:-0.0.0.0}"
    local gw_port="${DEPLOY_VARS["GATEWAY_PORT"]:-19001}"
    local web_port="${DEPLOY_VARS["WEB_PORT"]:-19000}"
    local python_version="${DEPLOY_VARS["PYTHON_VERSION"]}"

    local svc_name
    svc_name=$(gateway_service_name)
    local unit_file="/etc/systemd/system/${svc_name}.service"
    local dropin_dir="/etc/systemd/system/${svc_name}.service.d"
    local dropin_file="${dropin_dir}/env.conf"

    # gateway 日志独立目录（gateway.log 及轮转归档）；源码默认与其它日志同目录，
    # 由部署脚本显式指定 /var/log/agentos（Linux），可通过 .env.custom 覆盖。
    local gateway_log_dir="${DEPLOY_VARS["AGENTOS_GATEWAY_LOG_DIR"]:-/var/log/agentos}"
    local config_dir
    config_dir=$(gateway_get_config_dir)

    # 解析 jiuwenswarm-gateway 和 python bin/lib 目录的绝对路径（远程主机上）
    local gw_bin py_bindir py_libdir
    gw_bin=$(exec_on_host "${master_host}" "command -v jiuwenswarm-gateway" 2>/dev/null | tr -d '\r') || true
    [ -n "${gw_bin}" ] || error "jiuwenswarm-gateway not found on ${master_host}; run 'install' first"
    py_bindir=$(exec_on_host "${master_host}" "dirname \$(command -v python${python_version}) 2>/dev/null" | tr -d '\r') || py_bindir="/usr/local/bin"
    py_libdir="${py_bindir}/lib"

    # 获取目标主机现有的 PATH / LD_LIBRARY_PATH（安装前可能已被设置，需追加保留）
    local remote_path remote_ld_lib
    remote_path=$(exec_on_host "${master_host}" "echo \$PATH" 2>/dev/null | tr -d '\r') || remote_path=""
    remote_ld_lib=$(exec_on_host "${master_host}" "echo \${LD_LIBRARY_PATH:-}" 2>/dev/null | tr -d '\r') || remote_ld_lib=""

    # 解析 ingress master 预检脚本路径。
    local check_script=""
    gateway_resolve_check_script "${master_host}" check_script

    # 生成 unit 文件内容
    local exec_start_pre=""
    if [ -n "${check_script}" ]; then
        # 注意这里是换行
        exec_start_pre="ExecStartPre=${check_script}
"
    fi
    local unit_content
    unit_content="[Unit]
Description=Jiuwenswarm Gateway
After=network.target
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
${exec_start_pre}ExecStart=${gw_bin}
Environment=HOME=/root
Restart=on-failure
RestartSec=3
LimitNOFILE=${GATEWAY_NOFILE_LIMIT}

[Install]
WantedBy=multi-user.target"

    # 生成 drop-in 内容（覆盖 User + 注入环境变量）
    local dropin_content
    dropin_content="[Service]
User=
Environment=PATH=${py_bindir}:${remote_path}
Environment=LD_LIBRARY_PATH=${py_libdir}:${remote_ld_lib}
Environment=GATEWAY_HOST=${gw_host}
Environment=GATEWAY_PORT=${gw_port}
Environment=WEB_PORT=${web_port}
Environment=AGENTOS_GATEWAY_LOG_DIR=${gateway_log_dir}"
    dropin_content="${dropin_content}
Environment=JIUWENSWARM_RUNTIME_PROFILE=agentos
Environment=JIUWENSWARM_HOME=/root
Environment=JIUWENSWARM_GATEWAY_CONFIG_DIR=${config_dir}"
    if [ -n "${instance_name}" ]; then
        dropin_content="${dropin_content}
Environment=JIUWENSWARM_DATA_DIR=$(gateway_workspace_dir)"
    fi

    # 确保 gateway 日志目录存在且运行用户可写（服务以 root 运行，通常天然可写）
    exec_on_host "${master_host}" "mkdir -p '${gateway_log_dir}'" || true

    # 写本地临时文件后 copy_to_host 到目标主机（与 config 文件下发方式一致）
    info "Creating systemd unit ${svc_name} on ${master_host}..."
    local tmp_unit="/tmp/${svc_name}.service.$$"
    printf '%s\n' "${unit_content}" > "${tmp_unit}"
    copy_to_host "${master_host}" "${tmp_unit}" "${unit_file}"
    rm -f "${tmp_unit}"

    local tmp_dropin="/tmp/${svc_name}-env.conf.$$"
    printf '%s\n' "${dropin_content}" > "${tmp_dropin}"
    exec_on_host "${master_host}" "mkdir -p '${dropin_dir}'"
    copy_to_host "${master_host}" "${tmp_dropin}" "${dropin_file}"
    rm -f "${tmp_dropin}"

    exec_on_host "${master_host}" "systemctl daemon-reload"
    exec_on_host "${master_host}" "systemctl enable ${svc_name}" 2>/dev/null || true
    exec_on_host "${master_host}" "systemctl restart ${svc_name}" || error "Failed to start ${svc_name} on ${master_host}"

    # 健康检查：systemd active 且 GATEWAY_PORT/WEB_PORT 端口均处于 LISTEN，
    # 避免服务"刚开始即崩溃"时 is-active 短暂返回 active 而误报成功。
    local retry=0
    while [ ${retry} -lt ${GATEWAY_MAX_RETRY} ]; do
        sleep 2
        if exec_on_host "${master_host}" "systemctl is-active --quiet ${svc_name}" 2>/dev/null \
            && port_is_listening "${master_host}" "${gw_port}" \
            && port_is_listening "${master_host}" "${web_port}"; then
            success "Gateway service is running on ${master_host} (systemd: ${svc_name}) (ports ${gw_port}/${web_port} listening)"
            return 0
        fi
        retry=$((retry + 1))
        info "Waiting for gateway to start... (${retry}/${GATEWAY_MAX_RETRY})"
    done

    # 服务起不来：分别探测 systemd 状态与端口监听，明确给出是 gateway 未启动、还是启动了但端口未监听。
    # 直接取 systemctl is-active 的原始输出（active/inactive/failed/activating/auto-restart/deactivating 等），
    # 避免仅用 --quiet 判断导致正在重试启动(activating/auto-restart)被误报为 inactive。
    local gw_state
    gw_state=$(exec_on_host "${master_host}" "systemctl is-active ${svc_name} 2>/dev/null" | tr -d '\r')
    [ -n "${gw_state}" ] || gw_state="unknown"

    local gw_listen="no" web_listen="no"
    port_is_listening "${master_host}" "${gw_port}" && gw_listen="yes"
    port_is_listening "${master_host}" "${web_port}" && web_listen="yes"
    info "jiuwenswarm-gateway on ${master_host}: systemd=${gw_state}; port ${gw_port}(GATEWAY_PORT)=${gw_listen}, port ${web_port}(WEB_PORT)=${web_listen}"

    warning "netstat -ltn on ${master_host} (ports ${gw_port}/${web_port}):"
    exec_on_host "${master_host}" "netstat -ltn 2>/dev/null | grep -E ':(${gw_port}|${web_port})\\b' || true"
    warning "systemctl status ${svc_name} on ${master_host}:"
    exec_on_host "${master_host}" "systemctl status --no-pager -l ${svc_name} 2>/dev/null || true"
    error "jiuwenswarm-gateway did NOT start on ${master_host} (systemd=${gw_state}, ports ${gw_port}=${gw_listen}/${web_port}=${web_listen}). Check: journalctl -u ${svc_name} -n 50"
}

# nohup 模式启动（systemd 不可用时回退）
gateway_start_nohup() {
    local master_host="$1"
    local home_prefix="${2:-}"
    local instance_name="${DEPLOY_VARS["JIUWENSWARM_INSTANCE_NAME"]:-}"
    local gw_port="${DEPLOY_VARS["GATEWAY_PORT"]:-19001}"
    local web_port="${DEPLOY_VARS["WEB_PORT"]:-19000}"

    # gateway 日志独立目录（与 systemd 模式一致），通过环境变量传给进程
    local gateway_log_dir="${DEPLOY_VARS["AGENTOS_GATEWAY_LOG_DIR"]:-/var/log/agentos}"
    local config_dir
    config_dir=$(gateway_get_config_dir)
    exec_on_host "${master_host}" "mkdir -p '${gateway_log_dir}'" || true
    local log_dir_prefix="JIUWENSWARM_HOME=/root JIUWENSWARM_RUNTIME_PROFILE=agentos JIUWENSWARM_GATEWAY_CONFIG_DIR=${config_dir} AGENTOS_GATEWAY_LOG_DIR=${gateway_log_dir} "

    local start_cmd="${home_prefix}${log_dir_prefix}nohup jiuwenswarm-gateway </dev/null > /tmp/jiuwenswarm-gateway.log 2>&1 &"
    if [ -n "${instance_name}" ]; then
        start_cmd="${home_prefix}JIUWENSWARM_DATA_DIR=$(gateway_workspace_dir) ${log_dir_prefix}nohup jiuwenswarm-gateway </dev/null > /tmp/jiuwenswarm-gateway.log 2>&1 &"
    fi

    info "Starting jiuwenswarm-gateway on ${master_host} (nohup)..."
    # nohup 自身不能设置 fd 上限，在同一 shell 内先提高软限制再拉起进程。
    exec_on_host "${master_host}" "bash -c 'ulimit -n ${GATEWAY_NOFILE_LIMIT}; ${start_cmd}'"

    local retry=0
    while [ ${retry} -lt ${GATEWAY_MAX_RETRY} ]; do
        sleep 2
        if exec_on_host "${master_host}" "pgrep -f '[j]iuwenswarm-gateway$' >/dev/null 2>&1" \
            && port_is_listening "${master_host}" "${gw_port}" \
            && port_is_listening "${master_host}" "${web_port}"; then
            success "Gateway process is running on ${master_host} (ports ${gw_port}/${web_port} listening)"
            return 0
        fi
        retry=$((retry + 1))
        info "Waiting for gateway to start... (${retry}/${GATEWAY_MAX_RETRY})"
    done

    # 失败诊断：区分是进程没起来、还是起来了但端口未监听（对标 systemd 分支的 gw_state/监听探测）。
    local gw_proc="no" gw_listen="no" web_listen="no"
    exec_on_host "${master_host}" "pgrep -f '[j]iuwenswarm-gateway$' >/dev/null 2>&1" && gw_proc="yes"
    port_is_listening "${master_host}" "${gw_port}" && gw_listen="yes"
    port_is_listening "${master_host}" "${web_port}" && web_listen="yes"
    info "jiuwenswarm-gateway on ${master_host}: proc(alive)=${gw_proc}; port ${gw_port}(GATEWAY_PORT)=${gw_listen}, port ${web_port}(WEB_PORT)=${web_listen}"

    warning "netstat -ltn on ${master_host} (ports ${gw_port}/${web_port}):"
    exec_on_host "${master_host}" "netstat -ltn 2>/dev/null | grep -E ':(${gw_port}|${web_port})\\b' || true"
    error "Gateway process failed to start on ${master_host} (proc=${gw_proc}, ports ${gw_port}=${gw_listen}/${web_port}=${web_listen}). Check: /tmp/jiuwenswarm-gateway.log"
}

# 本机是否属于 config.yaml 的 cluster.master_nodes；返回 0 表示属于。
# 部署层据此安装 gateway（含 ExecStartPre VIP 拦截），启动时再判定是否持有 VIP。
# 无 master_nodes 配置视为单机模式：本机即 master 节点（向后兼容）。
gateway_is_master_node() {
    local nodes
    nodes=$(_master_nodes || true)
    if [ -z "${nodes}" ]; then
        warning "master_nodes not configured in ~/.agentos/deploy/config.yaml, treating local host as master (single-node compat)."
        return 0
    fi

    local local_ips local_ip master_node
    local_ips=$(hostname -I 2>/dev/null || echo "")
    for local_ip in ${local_ips}; do
        for master_node in ${nodes}; do
            if [ "${master_node}" = "${local_ip}" ]; then
                return 0
            fi
        done
    done
    # 单机通配：master_nodes 含 127.0.0.1 / 0.0.0.0 视为匹配本机
    for master_node in ${nodes}; do
        if [ "${master_node}" = "127.0.0.1" ] || [ "${master_node}" = "0.0.0.0" ]; then
            return 0
        fi
    done
    return 1
}

# 判断本机是否持有 ingress_virtual_ip（与 agentos-check-ingress-master 的 ExecStartPre 判定一致）。
# 未配置 VIP（单机/无 config 兼容）或本机持有 VIP → 0；配置了 VIP 但本机未持有 → 1。
gateway_holds_vip() {
    local vip
    vip=$(_ingress_vip || true)
    if [ -z "${vip}" ]; then
        return 0
    fi
    if hostname -I 2>/dev/null | tr ' ' '\n' | grep -qx "${vip}"; then
        return 0
    fi
    if ip addr show 2>/dev/null | grep -qw "${vip}"; then
        return 0
    fi
    return 1
}

# 带重试的端口就绪检查：网关部署前的前置端口检查改为轮询等待组件就绪，
# 避免 ADX/注册中心 systemd 已 active 但端口尚未监听时单次探测误报失败（如 ADX ingress 绑定滞后）。
gateway_wait_port() {
    local host="$1" port="$2" retry=0
    while [ ${retry} -lt ${GATEWAY_MAX_RETRY} ]; do
        if port_is_listening "${host}" "${port}"; then
            return 0
        fi
        retry=$((retry + 1))
        [ ${retry} -lt ${GATEWAY_MAX_RETRY} ] && sleep 2
    done
    return 1
}

gateway_migrate_legacy_config() {
    local host="$1"
    local workspace config_dir legacy previous_gateway target
    workspace=$(gateway_workspace_dir)
    config_dir=$(gateway_get_config_dir)
    legacy="${workspace}/config/config.yaml"
    previous_gateway="$(gateway_get_config_dir infra/config)/config.yaml"
    target="${config_dir}/config-gateway.yaml"

    local has_legacy=0 has_target=0
    if exec_on_host "${host}" "test -f '${previous_gateway}' || test -f '${legacy}'" 2>/dev/null; then
        has_legacy=1
    fi
    if exec_on_host "${host}" "test -f '${target}'" 2>/dev/null; then
        has_target=1
    fi
    if [ "${has_legacy}" = "0" ] && [ "${has_target}" = "0" ]; then
        return 0
    fi

    local remote_template="/tmp/agentos-gateway-template.$$.yaml"
    copy_to_host "${host}" "${GATEWAY_CONFIG_FILE}" "${remote_template}"
    local py="python${DEPLOY_VARS["PYTHON_VERSION"]}"
    local common_args="--workspace '${workspace}' --template '${remote_template}' --gateway-dir '${config_dir}'"

    if [ "${has_legacy}" = "1" ]; then
        info "Migrating legacy AgentOS config on ${host}"
        if ! exec_on_host "${host}" \
            "JIUWENSWARM_RUNTIME_PROFILE=agentos ${py} -m jiuwenswarm.agentos_migration ${common_args} --legacy-gateway-config '${previous_gateway}'"; then
            exec_on_host "${host}" "rm -f '${remote_template}'" || true
            error "Failed to migrate legacy AgentOS config on ${host}"
        fi
        success "Legacy AgentOS config migrated on ${host}"
    fi

    if [ "${has_legacy}" = "1" ] || [ "${has_target}" = "1" ]; then
        info "Refreshing deploy-owned Gateway config fields on ${host}: ${target}"
        if ! exec_on_host "${host}" \
            "JIUWENSWARM_RUNTIME_PROFILE=agentos ${py} -m jiuwenswarm.agentos_migration ${common_args} --refresh-deploy-owned"; then
            exec_on_host "${host}" "rm -f '${remote_template}'" || true
            error "Failed to refresh deployed Gateway config fields on ${host}"
        fi
        success "Gateway deploy-owned fields refreshed on ${host}"
    fi
    exec_on_host "${host}" "rm -f '${remote_template}'" || true
}

gateway_deploy_process() {
    # gateway 部署跟随 master_nodes：本机属于 master_nodes 即安装 systemd 服务，
    # 不区分 VIP 持有；启动时由系统单元的 ExecStartPre (= check-ingress-master) 判定是否持有 VIP。
    if ! gateway_is_master_node; then
        warning "Local host is not in config.yaml cluster.master_nodes, skip gateway deploy process."
        return 0
    fi

    local master_host
    master_host=$(get_local_ip)   # 本机即 ingress master，gateway 部署在本机
    local instance_name="${DEPLOY_VARS["JIUWENSWARM_INSTANCE_NAME"]}"

    # 幂等保护：服务已运行时跳过整个部署（与 agent-registry 一致），
    # 避免重复 up 触发 jiuwenswarm-init 重建工作区 + systemctl restart 重启运行中进程、
    # 以及 nohup 模式重复拉起；配置更新需先 down 再 up。
    local svc_name
    svc_name=$(gateway_service_name)
    if gateway_has_systemd "${master_host}"; then
        if exec_on_host "${master_host}" "systemctl is-active --quiet ${svc_name}" 2>/dev/null; then
            warning "${svc_name} already running; run 'down' first to redeploy"
            return 0
        fi
    fi
    if exec_on_host "${master_host}" "pgrep -f '[j]iuwenswarm-gateway$' >/dev/null 2>&1"; then
        warning "jiuwenswarm-gateway process already alive (unit not active: deactivating/legacy nohup); run 'down' first to redeploy"
        return 0
    fi

    info "Deploying gateway on ${master_host}..."

    # 前置端口检查仅对实际持有 ingress_virtual_ip 的节点执行：
    # 非持有者不会启动 gateway/registry（启动由 ExecStartPre 判定 VIP 归属），
    # 且探测 VIP 会落到 SSH 分支、依赖节点间免密，缺失时反而误报失败，故跳过。
    if gateway_holds_vip; then
        # ADX/注册中心 systemd 已 active 但组件端口可能仍需数秒才就绪，
        # 单次探测会命中竞态窗口而误报失败，故等待 GATEWAY_MAX_RETRY 次（每次间隔 2s）。
        if ! gateway_wait_port "${DEPLOY_VARS["INGRESS_VIP"]}" "${DEPLOY_VARS["REGISTRY_PORT"]}"; then
            error "AgentRegistry not reachable on ${DEPLOY_VARS["INGRESS_VIP"]}:${DEPLOY_VARS["REGISTRY_PORT"]} after ${GATEWAY_MAX_RETRY} retries; ensure 'agent-gateway' is up before jiuwenswarm"
        fi
    else
        info "Local host does not hold ingress VIP, skipping pre-deploy port checks"
    fi

    gateway_gen_config "${master_host}"

    local config_dir as_config_dir gateway_config
    config_dir=$(gateway_get_config_dir)
    as_config_dir="$(gateway_workspace_dir)/config"
    gateway_config="${config_dir}/config-gateway.yaml"

    local as_config_exists=0
    if exec_on_host "${master_host}" "test -f '${as_config_dir}/config.yaml'" 2>/dev/null; then
        as_config_exists=1
    fi

    # 升级：旧共享配置 -> Gateway 独立配置；已存在的 Gateway 配置只刷新
    # deploy-owned 字段，保留用户配置。迁移/刷新在 init 之前执行，
    # 因为 init 会补齐/保留 AS 配置，但不会生成 AgentOS Gateway 配置。
    gateway_migrate_legacy_config "${master_host}"

    local home_prefix="JIUWENSWARM_HOME=/root "
    local init_cmd="${home_prefix}JIUWENSWARM_RUNTIME_PROFILE=agentos jiuwenswarm-init"
    if [ -n "${instance_name}" ]; then
        init_cmd="${home_prefix}JIUWENSWARM_RUNTIME_PROFILE=agentos JIUWENSWARM_DATA_DIR=$(gateway_workspace_dir) jiuwenswarm-init"
    fi
    if [ "${as_config_exists}" = "0" ]; then
        init_cmd="${init_cmd} -f"
    fi
    init_cmd="${init_cmd} </dev/null"

    info "Running jiuwenswarm-init on ${master_host}..."
    if exec_on_host "${master_host}" "${init_cmd}"; then
        success "jiuwenswarm-init completed on ${master_host}"
    else
        error "Failed to run jiuwenswarm-init on ${master_host}"
    fi

    exec_on_host "${master_host}" "mkdir -p '${config_dir}' '${as_config_dir}'"
    if exec_on_host "${master_host}" "test -f '${gateway_config}'" 2>/dev/null; then
        info "Keeping existing/migrated Gateway config: ${gateway_config}"
    else
        info "Copying rendered Gateway config to ${master_host}:${config_dir}/..."
        copy_to_host "${master_host}" "${GATEWAY_CONFIG_FILE}" "${gateway_config}"
    fi
    # Gateway/AS 共用一份 env，落到 AS 配置目录。
    copy_to_host "${master_host}" "${SHARED_ENV_FILE}" "${as_config_dir}/.env"

    # 启动 gateway：优先 systemd，不可用时回退 nohup
    if gateway_has_systemd "${master_host}"; then
        gateway_start_systemd "${master_host}" "0"
    else
        warning "systemd not available on ${master_host}, falling back to nohup mode"
        gateway_start_nohup "${master_host}" "${home_prefix}"
    fi
}

# systemd 模式停止，不禁用开机自启动
gateway_stop_systemd() {
    local master_host="$1"
    local svc_name
    svc_name=$(gateway_service_name)
    info "Stopping gateway service on ${master_host}..."
    exec_on_host "${master_host}" "systemctl stop ${svc_name} 2>/dev/null || true"
    success "Gateway service stopped on ${master_host}"
}

# nohup 模式停止
gateway_stop_nohup() {
    local master_host="$1"
    local instance_name="${DEPLOY_VARS["JIUWENSWARM_INSTANCE_NAME"]:-}"
    if [ -n "${instance_name}" ]; then
        exec_on_host "${master_host}" "pkill -f 'JIUWENSWARM_DATA_DIR=$(gateway_workspace_dir).*[j]iuwenswarm-gateway' || true"
    else
        exec_on_host "${master_host}" "pkill -f '[j]iuwenswarm-gateway' || true"
    fi
    success "Gateway stopped on ${master_host}"
}

gateway_undeploy_process() {
    # 与 up 对称：gateway 部署跟随 master_nodes，仅对本机属于 master_nodes 停止 gateway。
    if ! gateway_is_master_node; then
        warning "Local host is not in config.yaml cluster.master_nodes, skip stopping jiuwenswarm-gateway."
        return 0
    fi

    local master_host
    master_host=$(get_local_ip)
    info "Stopping gateway on ${master_host}..."

    if gateway_has_systemd "${master_host}"; then
        gateway_stop_systemd "${master_host}"
    else
        gateway_stop_nohup "${master_host}"
    fi

    success "Gateway stopped on ${master_host}"
}

deploy_gateway() {
    gateway_deploy_process
}

uninstall_gateway() {
    gateway_undeploy_process
}
