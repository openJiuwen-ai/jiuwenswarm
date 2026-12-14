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
REPO_ROOT = SCRIPT_DIR.parent.parent  # 脚本位于 docker/jiuwenswarm-ee/，需上溯两层才是仓库根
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


def apply_react_max_iterations(data) -> bool:
    """按 AGENT_SERVER_REACT_MAX_ITER 写入或删除 react.max_iterations。

    未设置或空字符串时不写该项，与个人版模板一样表示不限制。
    正整数写入上限。0、负数、前导零或其他文字视为非法。
    """
    raw = os.getenv("AGENT_SERVER_REACT_MAX_ITER")
    react = data.get("react")
    if raw is None or raw.strip() == "":
        if isinstance(react, dict):
            react.pop("max_iterations", None)
        return True
    text = raw.strip()
    if not text.isdigit() or text[0] == "0":
        logger.error(
            "AGENT_SERVER_REACT_MAX_ITER must be a positive integer or unset, got %r",
            raw,
        )
        return False
    if not isinstance(react, dict):
        react = {}
        data["react"] = react
    react["max_iterations"] = int(text)
    return True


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
    if not apply_react_max_iterations(data):
        return 1
    setpath(data, "react.evolution.enabled", False)
    # 用户面组织视图保持关闭，与模板一致。
    setpath(data, "experimental.team_organization_ui_enabled", False)
    # 沙箱可插拔：由部署工具 SANDBOX_TYPE 控制（jiuwenbox / jiuwenbox-lite 启用沙箱域）
    # 其余值（含 off）整个 sandbox 域不写入，业务路由走 LOCAL 直跑
    # jiuwenbox-lite 是 OCP 受控验证入口：后端 sandbox.type 仍写 jiuwenbox，
    # Lite 运行时由策略文件顶层 runtime: lite 决定；
    # 部署包通过 JIUWENBOX_POLICY_PATH 指向 lite-policy.yaml
    sandbox_type = os.getenv("SANDBOX_TYPE", "jiuwenbox").strip().lower()
    sandbox_enabled = sandbox_type in ("jiuwenbox", "jiuwenbox-lite")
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

    inject_feishu_bots(data)

    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as f:
        parser.dump(data, f)

    logger.info("generated %s (from %s)", dest, SRC_FILE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
