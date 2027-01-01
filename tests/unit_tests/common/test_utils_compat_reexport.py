# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""兼容再导出回归：外部插件和历史代码从 common.utils 导入 paths 函数时不能 ImportError。"""

import jiuwenswarm.common.utils as compat
import jiuwenswarm.common.paths as paths


def test_paths_functions_reexported_from_utils():
    expected = [
        "get_agent_home_dir",
        "get_agent_root_dir",
        "get_agent_sessions_dir",
        "get_agent_skills_dir",
        "get_agent_teams_dir",
        "get_agent_workspace_dir",
        "get_builtin_skills_dir",
        "get_checkpoint_dir",
        "get_config_dir",
        "get_config_file",
        "get_cron_jobs_path",
        "get_deepagent_todo_dir",
        "get_deepagent_user_md_path",
        "get_default_project_session_workspace_dir",
        "get_default_project_workspace_dir",
        "get_env_file",
        "get_gateway_config_file",
        "get_gateway_config_template",
        "get_heartbeat_jobs_path",
        "get_logs_dir",
        "get_package_avatar_cache_dir",
        "get_project_skills_dirs",
        "get_root_dir",
        "get_runtime_state_path",
        "get_user_home",
        "get_user_workspace_dir",
        "get_workspace_dir",
        "migrate_profile_data_root_layout",
        "reset_path_caches",
    ]
    for name in expected:
        assert hasattr(compat, name), f"utils 缺少再导出 {name}"
        assert getattr(compat, name) is getattr(paths, name), f"{name} 不是 paths 的同一对象"
