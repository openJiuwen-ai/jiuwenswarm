# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Start the Gateway with Swarm workspace and system package preparation."""

import os


def main() -> None:
    # Resolve the instance before either workspace paths or Gateway config are loaded.
    from agent_gateway.dotenv_early import parse_dotenv_early

    parse_dotenv_early()

    from jiuwenswarm.common._build_config import DISPLAY_NAME
    from jiuwenswarm.common.utils import prepare_local_gateway_config

    env = os.environ.copy()
    prepare_local_gateway_config(env)
    try:
        from jiuwenswarm.common.file_download_token import inject_file_download_secret_env

        inject_file_download_secret_env(env)
    except Exception:  # noqa: BLE001 - download secret injection is best effort
        pass
    env.setdefault("AGENT_GATEWAY_APP_DISPLAY_NAME", DISPLAY_NAME)
    os.environ.update(env)

    from agent_gateway.app_gateway import main as gateway_main
    from jiuwenswarm.extensions_v2.installation import prepare_for_launch

    prepare_for_launch()
    gateway_main()


if __name__ == "__main__":
    main()
