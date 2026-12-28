#!/usr/bin/env bash
set -euo >/dev/null 2>&1

info() { echo -e "\033[36m=== $@ ===\033[0m"; }
success() { echo -e "\033[32m✅ $@\033[0m"; }
warning() { echo -e "\033[33m⚠️  $@\033[0m"; }
error() { echo -e "\033[31m❌ $@\033[0m"; exit 1; }

print_array() {
    local array_name="$1"
    local -n arr_ref="$1"

    echo -e "\033[33m$ ${array_name}\033[0m"

    if [[ ! "$(declare -p ${array_name})" =~ "declare -a" && ! "$(declare -p ${array_name})" =~ "declare -A" ]]; then
        echo -e "\033[31m[ERROR] ${array_name} is not a bash array variable!\033[0m"
        return 1
    fi

    for key in "${!arr_ref[@]}"; do
        echo -e "\033[36m  ├─ ${array_name}[${key}] = ${arr_ref[${key}]}\033[0m"
    done

    echo -e "\033[33m  └─ Total elements count: ${#arr_ref[@]}\033[0m\n"
}

swarm_unit_install_path() {
    local dir="${SWARM_UNIT_INSTALL_PATH:-/etc/systemd/system}"
    [[ "$dir" =~ ^/[a-zA-Z0-9_./+-]+$ && "$dir" != *//* && "$dir/" != */../* && "$dir/" != */./* ]] || {
        echo "Invalid SWARM_UNIT_INSTALL_PATH" >&2
        return 1
    }
    printf '%s\n' "${dir%/}"
}

# Stage the default instance locally without contacting systemd.
swarm_stage_systemd_units() {
    local dir gateway_bin web_bin
    dir=$(swarm_unit_install_path) || return 1
    [[ -n "$dir" && "$dir" != /etc/systemd/system ]] || error "Missing slot directory"
    gateway_bin=$(command -v jiuwenswarm-gateway) || error "Missing jiuwenswarm-gateway"
    web_bin=$(command -v jiuwenswarm-web) || error "Missing jiuwenswarm-web"
    mkdir -p "$dir" || return 1
    gateway_render_unit "$gateway_bin" "${SWARM_SERVICE_PREFLIGHT:-}" > "$dir/jiuwenswarm-gateway.service" || return 1
    web_render_unit "$web_bin" '${SWARM_WEB_HOST}' '${SWARM_WEB_PORT}' '${SWARM_WEB_PROXY}' > "$dir/jiuwenswarm-web.service"
}

swarm_uses_slot_units() {
    [[ -n "${SWARM_UNIT_INSTALL_PATH:-}" && "${SWARM_UNIT_INSTALL_PATH%/}" != /etc/systemd/system ]]
}

# Runs on the target. Only publish individual files, never a drop-in directory.
swarm_unit_links() {
    local action="$1" dir="$2" unit="$3.service" system="$4"
    local src dst path name target removed=0
    local -a files=("$unit")
    [[ ! -L "$system/$unit.d" && ! -L "$dir/$unit.d" ]] || return 1
    if [[ "$action" == up ]]; then
        for src in "$dir/$unit.d/"*.conf; do
            [[ -f "$src" ]] || continue
            files+=("$unit.d/${src##*/}")
        done
        # Check all destinations before publishing any of them.
        for name in "${files[@]}"; do
            src="$dir/$name"
            dst="$system/$name"
            [[ -s "$src" && -f "$src" && ! -L "$src" ]] || return 1
            if [[ -e "$dst" || -L "$dst" ]]; then
                [[ -L "$dst" && "$(readlink "$dst")" == "$src" ]] || {
                    echo "Refusing to replace $dst" >&2
                    return 1
                }
            fi
        done
        mkdir -p "$system/$unit.d" || return 1
        for name in "${files[@]}"; do
            [[ -L "$system/$name" ]] || ln -s "$dir/$name" "$system/$name" || return 1
        done
    elif [[ "$action" == down ]]; then
        if [[ -L "$system/$unit" && "$(readlink "$system/$unit")" == "$dir/$unit" ]]; then
            systemctl stop "$unit" || return 1
            removed=1
        fi
        # enable can link either to the fragment or via the published unit.
        for path in "$system/"*.wants/"$unit" "$system/"*.requires/"$unit"; do
            [[ -L "$path" && ! -L "${path%/*}" ]] || continue
            target=$(readlink -f "$path") || continue
            if [[ "$target" == "$dir/$unit" ]]; then
                rm -f "$path" || return 1
                removed=1
            fi
        done
        for dst in "$system/$unit.d/"*.conf "$system/$unit"; do
            name=${dst#"$system/"}
            if [[ -L "$dst" && "$(readlink "$dst")" == "$dir/$name" ]]; then
                rm -f "$dst" || return 1
                removed=1
            fi
        done
        [[ "$removed" == 1 ]] || return 0
        rmdir "$system/$unit.d" 2>/dev/null || true
    else
        return 1
    fi
    systemctl daemon-reload
}

# Use the same logic for local and SSH targets, without installing a helper.
swarm_manage_unit_links() {
    local host="$1" action="$2" service="$3" dir
    dir=$(swarm_unit_install_path) || return 1
    [[ -n "$dir" && "$dir" != /etc/systemd/system && "$service" =~ ^jiuwenswarm-(gateway|web)[a-zA-Z0-9_.-]*$ ]] || return 1
    [[ "$action" == up || "$action" == down ]] || return 1
    exec_on_host "$host" "bash -s <<'SWARM_LINKS'
$(declare -f swarm_unit_links)
swarm_unit_links '$action' '$dir' '$service' /etc/systemd/system
SWARM_LINKS"
}

swarm_stop_systemd_unit() {
    if swarm_uses_slot_units; then
        swarm_manage_unit_links "$1" down "$2"
    else
        exec_on_host "$1" "systemctl stop $2 2>/dev/null || true"
    fi
}

swarm_install_systemd_unit() (
    local host="$1" service="$2" unit="$3" dropin="$4"
    local dir tmp
    dir=$(swarm_unit_install_path) || exit 1
    [[ "$service" =~ ^jiuwenswarm-(gateway|web)[a-zA-Z0-9_.-]*$ ]] || error "Invalid Swarm service name"
    if swarm_uses_slot_units; then
        [[ -n "$dir" ]] || exit 1
        exec_on_host "$host" "test -s '$dir/$service.service' &&
            test ! -L '$dir/$service.service.d' && test ! -L '$dir/$service.service.d/env.conf'" ||
            error "Missing staged unit or unsafe drop-in path: $service"
    fi
    tmp=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$tmp"' EXIT
    if ! swarm_uses_slot_units; then
        printf '%s\n' "$unit" > "$tmp/unit" || exit 1
        copy_to_host "$host" "$tmp/unit" "$dir/$service.service" || exit 1
    fi
    printf '%s\n' "$dropin" > "$tmp/env.conf" || exit 1
    exec_on_host "$host" "mkdir -p '$dir/$service.service.d'" || exit 1
    copy_to_host "$host" "$tmp/env.conf" "$dir/$service.service.d/env.conf" || exit 1
    if swarm_uses_slot_units; then
        swarm_manage_unit_links "$host" up "$service" || exit 1
        exec_on_host "$host" "systemctl enable $service" || exit 1
    else
        exec_on_host "$host" "systemctl daemon-reload" || exit 1
        exec_on_host "$host" "systemctl enable $service" 2>/dev/null || true
    fi
)
