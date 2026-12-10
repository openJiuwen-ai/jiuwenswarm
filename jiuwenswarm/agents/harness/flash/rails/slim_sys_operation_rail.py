# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SlimSysOperationRail — SysOperationRail minus the retired tools.

powershell is fully covered by bash (shell_type=powershell, identical
parameter surface); list_files is fully covered by glob. Overriding
``init`` keeps both out of ability_manager entirely — they never appear
in tools[], navigation, or the search corpus. glob / read_file register
the flash-enhanced variants (mtime-sorted gitignore glob, parallel
multi-file read). Being a SysOperationRail subclass, subagent rail
inheritance still detects it and reuses this slim rail instead of adding
a stock one.

Keep this init in sync with
``openjiuwen.harness.rails.sys_operation_rail.SysOperationRail.init``
when upgrading agent-core.
"""

from __future__ import annotations

from openjiuwen.harness.rails.sys_operation_rail import SysOperationRail


class SlimSysOperationRail(SysOperationRail):
    """SysOperationRail minus powershell / list_files."""

    def init(self, agent) -> None:
        from openjiuwen.harness.rails._multimodal import (
            should_enable_read_image_multimodal,
        )
        from openjiuwen.harness.tools.code import CodeTool
        from openjiuwen.harness.tools.filesystem import (
            GrepTool,
            WriteFileTool,
        )

        from ..tools.flash_bash_tool import FlashBashTool
        from ..tools.flash_edit_tool import FlashEditFileTool
        from ..tools.flash_glob_tool import FlashGlobTool
        from ..tools.flash_read_tool import FlashReadFileTool

        from jiuwenswarm.agents.harness.common.read_file_image_support import (
            build_read_file_image_kwargs,
        )

        lang = agent.system_prompt_builder.language
        agent_id = getattr(getattr(agent, "card", None), "id", None)

        def _image_multimodal_resolver() -> bool:
            # 调用时求值：切模型后 read_file 的内联行为跟随当前模型能力。
            return should_enable_read_image_multimodal(
                agent,
                self._enable_read_image_multimodal,
            )

        read_tool = FlashReadFileTool(
            self.sys_operation,
            lang,
            agent_id,
            # resolver 仅在 core 提供 image_multimodal_resolver 参数时透传；锁定 core
            # （8215f2c 的 enable_image_multimodal 是纯 bool）退回构造时求值的静态值。
            **build_read_file_image_kwargs(
                _image_multimodal_resolver,
                enable_image_multimodal=_image_multimodal_resolver(),
            ),
        )

        def background_host():
            return getattr(agent, "flash_background_host", None)

        read_tool.background_host = background_host
        write_tool = WriteFileTool(self.sys_operation, lang, agent_id)
        edit_tool = FlashEditFileTool(self.sys_operation, lang, agent_id)
        glob_tool = FlashGlobTool(self.sys_operation, lang, agent_id)
        grep_tool = GrepTool(self.sys_operation, lang, agent_id)
        bash_tool = FlashBashTool(
            self.sys_operation,
            lang,
            agent_id=agent_id,
            deny_patterns=self._bash_deny_patterns,
        )
        policy = getattr(bash_tool.card, "background", None)

        def background_unsupported():
            return getattr(agent, "flash_background_unsupported", False) is True

        bash_tool.background_unsupported = background_unsupported
        if policy is not None:
            from jiuwenswarm.common.config import get_config
            threshold = (get_config().get("flash") or {}).get("auto_background_after_ms")
            if isinstance(threshold, int) and not isinstance(threshold, bool) and threshold > 0:
                policy.auto_background_after_ms = threshold

        if self._read_only:
            self.tools = [read_tool, glob_tool, grep_tool, bash_tool]
        else:
            self.tools = [
                read_tool,
                write_tool,
                edit_tool,
                glob_tool,
                grep_tool,
                bash_tool,
            ]

        if self._with_code_tool and not self._read_only:
            self.tools.append(CodeTool(self.sys_operation, lang, agent_id))

        # 工具 id 形如 "write_file_<agent_id>"，与 SysOperation 实例无关；若上一次
        # agent 生命周期里的同名工具仍残留在 resource_mgr，旧工具实例会持有过期的
        # SysOperation 引用，导致 SANDBOX 切换时 fs/shell 调用走 LOCAL 并写穿宿主。
        # 这些工具是 stateful（card.stateless 默认 False），add_ability 对 stateful
        # 工具会在 resource_mgr 里以 refresh=True 重绑（后注册者胜），残留旧实例
        # 天然被本次注册的断实例替换。
        for tool in self.tools:
            agent.ability_manager.add_ability(tool.card, tool)


__all__ = ["SlimSysOperationRail"]
