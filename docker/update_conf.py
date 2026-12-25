#!/usr/bin/env python3
"""企业版 config.yaml 生成器
用法：python3 update_conf.py [config_dir]（缺省 = $JIUWENSWARM_CONFIG_DIR；config.yaml 文件名固定）
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from ruamel.yaml import YAML

logger = logging.getLogger("update_conf")

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
SRC_FILE = REPO_ROOT / "jiuwenswarm" / "resources" / "config.yaml"
DEFAULT_CONFIG_DIR = Path.home() / ".jiuwenswarm" / "config"


def config_dir() -> Path:
    """配置目录：CLI 参数（argv[1]）> ``JIUWENSWARM_CONFIG_DIR`` > 默认目录。"""
    if len(sys.argv) > 1:
        return Path(sys.argv[1]).expanduser()
    env = os.getenv("JIUWENSWARM_CONFIG_DIR", "").strip()
    return Path(env).expanduser() if env else DEFAULT_CONFIG_DIR


def setpath(d, dotted_path: str, value) -> None:
    """等价 yq eval '.a.b.c = value'：中间键不存在则创建。"""
    keys = dotted_path.split(".")
    cur = d
    for key in keys[:-1]:
        node = cur.get(key)
        if not isinstance(node, dict):
            node = {}
            cur[key] = node
        cur = node
    cur[keys[-1]] = value


def _env_int(name: str, default: int) -> int:
    """读整型 env；未设/非法回落 default（``<=0`` 合法，消费端归一为禁用淘汰）。"""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("env %s=%r 非整数，回落默认 %s", name, raw, default)
        return default


def _env_bool(name: str, default: bool) -> bool:
    """读布尔 env；未设/非法回落 default。

    必须写 YAML 原生布尔：消费端用 ``bool(cfg.get("enabled", False))`` 判开关，
    对非空字符串恒为 True——若走 ``${VAR:-default}`` 字符串占位符，展开出的
    "false" 也会被判成开启，开关将永远关不掉。
    容忍部署侧把值写成带引号的形式（如 ``="true"``，引号会成为值的一部分）。
    """
    raw = os.getenv(name, "").strip().strip("\"'").lower()
    if not raw:
        return default
    if raw in ("true", "1", "yes", "on"):
        return True
    if raw in ("false", "0", "no", "off"):
        return False
    logger.warning("env %s=%r 非布尔，回落默认 %s", name, raw, default)
    return default


def _env_str(name: str, default: str) -> str:
    """读字符串 env；未设或空白回落 default；剥掉部署侧误带的成对引号。"""
    raw = os.getenv(name, "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("\"", "'"):
        raw = raw[1:-1].strip()
    return raw or default


def inject_feishu_bots(data) -> None:
    """原 gen_gateway_config_file 的 FEISHU_BOTS 注入，改由 env 驱动。"""
    data["channels"]["feishu"] = {}
    bots = os.getenv("FEISHU_BOTS", "").strip()
    for line in bots.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(":", 2)
        if len(parts) != 3:
            logger.warning(
                "FEISHU_BOTS 行格式非法（应为 bot_name:app_id:app_secret）: %r", line
            )
            continue
        bot_name, app_id, app_secret = parts
        data["channels"]["feishu"][bot_name] = {
            "app_id": app_id,
            "app_secret": app_secret,
            "encrypt_key": "",
            "verification_token": "",
            "allow_from": [],
            "enable_streaming": True,
            "chat_id": "",
            "enabled": True,
        }


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="[update_conf] %(levelname)s %(message)s")

    dest = config_dir() / "config.yaml"
    if not SRC_FILE.is_file():
        logger.error("source not found: %s", SRC_FILE)
        return 1

    parser = YAML()
    parser.preserve_quotes = True
    data = parser.load(SRC_FILE)

    # 企业版恒为 http
    # 动态模式：extension 客户端优先、type 无读者；
    # 静态模式：无 agent-runtime，回退分支需要 http 走 HttpSse 客户端
    setpath(data, "gateway.agent_client.type", "http")
    setpath(data, "gateway.edition", "enterprise")
    setpath(data, "config.source", "enterprise")
    setpath(data, "gateway.session_map_scope", "${GATEWAY_SESSION_MAP_SCOPE:-per_chat_bot}")
    setpath(data, "react.max_iterations", "${AGENT_SERVER_REACT_MAX_ITER:-120}")
    setpath(data, "react.evolution.enabled", False)
    # 沙箱可插拔：由部署工具 JIUWENBOX_ENABLED 控制
    # 关闭时整个 sandbox 域不写入，业务路由走 LOCAL 直跑
    sandbox_enabled = os.getenv("JIUWENBOX_ENABLED", "true").strip().lower() == "true"
    if sandbox_enabled:
        setpath(data, "sandbox.enabled", True)
        setpath(data, "sandbox.startup_mode", "external")
        # 空闲 reaper 周期:稳态沙箱数 ≈ 创建速率 × idle_ttl,须与 Box 内存
        # 容量匹配(14.4MB/个,2Gi ≈ 145 个);env 可调(issue#5718)。
        # 默认 180/60:高速率短会话(18.4/min)下稳态 ≈55 个 ≈800MB,2Gi 内安全。
        setpath(
            data,
            "sandbox.idle_ttl_seconds",
            _env_int("JIUWENBOX_IDLE_TTL_SECONDS", 180),
        )
        setpath(
            data,
            "sandbox.idle_check_interval",
            _env_int("JIUWENBOX_IDLE_CHECK_INTERVAL_SECONDS", 60),
        )
        setpath(data, "sandbox.url", "${JIUWENBOX_URL:-http://127.0.0.1:8321}")
        setpath(data, "sandbox.type", "jiuwenbox")
    setpath(data, "channels.ssh.host_key_path", "${JIUWENSWARM_CONFIG_DIR:-}/ssh_host_key")

    # ---- agent_observability / team_observability: env 驱动（企业版观测开关）----
    # 直读 env 写 YAML 原生类型，不走 "${VAR:-default}" 字符串占位符：
    # ① resolve_env_vars 是 YAML 解析后的字符串替换，enabled 展开成 "false"/"true"
    #   字符串后，消费端 bool(cfg.get("enabled", False)) 对非空字符串恒为 True；
    # ② ${} 的 env 查找链在任务 overlay 绑定期 miss 即回落默认（get_local_config
    #   的 seal 语义），部署注入的进程 env 会被静默丢弃；
    # ③ 未设变量时回落下方默认值（与上游出厂模板语义一致：agent=false、team=true、
    #   exporter=file、endpoint=localhost），脱离 Workswarm K8s 形态时无感兜底。
    # 注意：模板 config.yaml 该两段若新增 ${} 占位键，必须在此一一 setpath 覆盖，
    # 否则会以字符串形式漏进企业版产物、由运行时 resolve_env_vars 按默认值展开。
    setpath(data, "agent_observability.enabled", _env_bool("AGENT_OBSERVABILITY_ENABLED", False))
    setpath(data, "agent_observability.exporter", _env_str("AGENT_OBSERVABILITY_EXPORTER", "file"))
    setpath(data, "agent_observability.endpoint", _env_str("AGENT_OBSERVABILITY_ENDPOINT", "http://localhost:4317"))
    setpath(data, "agent_observability.service_name", _env_str("AGENT_OBSERVABILITY_SERVICE_NAME", "jiuwenswarm-agent"))
    setpath(data, "agent_observability.langfuse_public_key", _env_str("LANGFUSE_PUBLIC_KEY", ""))
    setpath(data, "agent_observability.langfuse_secret_key", _env_str("LANGFUSE_SECRET_KEY", ""))
    setpath(data, "team_observability.enabled", _env_bool("TEAM_OBSERVABILITY_ENABLED", True))
    setpath(data, "team_observability.exporter", _env_str("TEAM_OBSERVABILITY_EXPORTER", "file"))
    setpath(data, "team_observability.endpoint", _env_str("TEAM_OBSERVABILITY_ENDPOINT", "http://localhost:4317"))
    setpath(data, "team_observability.service_name", _env_str("TEAM_OBSERVABILITY_SERVICE_NAME", "jiuwenswarm"))
    setpath(data, "team_observability.langfuse_public_key", _env_str("LANGFUSE_PUBLIC_KEY", ""))
    setpath(data, "team_observability.langfuse_secret_key", _env_str("LANGFUSE_SECRET_KEY", ""))

    inject_feishu_bots(data)

    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as f:
        parser.dump(data, f)

    logger.info("generated %s (from %s)", dest, SRC_FILE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
