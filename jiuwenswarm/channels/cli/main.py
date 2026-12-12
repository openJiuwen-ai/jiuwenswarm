# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Root ``jiuwenswarm`` CLI entry point."""

from __future__ import annotations

import logging
import os
import sys


logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)


def main() -> None:
    if "--lh" in sys.argv[1:]:
        # ``--lh`` 走 long-horizon 控制器流程；不带该参数时保持原有行为。
        from jiuwenswarm.lh.cli import main as lh_main, split_lh_flag

        sys.exit(lh_main(split_lh_flag(sys.argv[1:])[1], prog="jiuwenswarm --lh"))
    if len(sys.argv) >= 2 and sys.argv[1] == "presentation":
        from jiuwenswarm.channels.cli.presentation import main as presentation_main

        sys.exit(presentation_main(sys.argv[2:]))
    if len(sys.argv) >= 2 and sys.argv[1] == "extension":
        from jiuwenswarm.channels.cli.extension import main as extension_main

        sys.exit(extension_main(sys.argv[2:]))
    # 启动阶段（模块导入、YAML 配置加载、日志 handler 创建、dotenv 解析、
    # 参数解析）被 Ctrl+C 中断时，避免抛出裸 KeyboardInterrupt 堆栈——与
    # run_chat 内部的优雅退出语义（exit 130）保持一致。
    try:
        from jiuwenswarm.dotenv_early import parse_dotenv_early
        parse_dotenv_early("jiuwenswarm")

        from jiuwenswarm.channels.cli.chat import build_parser as build_chat_parser
        from jiuwenswarm.channels.cli.chat import run_chat
    except KeyboardInterrupt:
        logging.warning("Interrupted during startup. Exiting.")
        sys.exit(130)

    if os.environ.get("JIUWENSWARM_SKIP_DOTENV", "").strip() != "1":
        try:
            from dotenv import load_dotenv
            from jiuwenswarm.common.utils import get_env_file

            load_dotenv(
                dotenv_path=get_env_file(), override=False, encoding="utf-8-sig"
            )
        except ImportError:
            pass
        except KeyboardInterrupt:
            logging.warning("Interrupted during startup. Exiting.")
            sys.exit(130)

    argv = sys.argv[1:]
    if argv and argv[0] == "chat":
        argv = argv[1:]

    try:
        chat_parser = build_chat_parser()
        chat_args = chat_parser.parse_args(argv)
    except KeyboardInterrupt:
        logging.warning("Interrupted during startup. Exiting.")
        sys.exit(130)
    sys.exit(run_chat(chat_args))


if __name__ == "__main__":
    main()
