# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Rail Extension Manager - 管理用户自定义的 Rail 扩展."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib
import importlib.util
import json
import logging
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List
from uuid import uuid4

from jiuwenswarm.common.utils import get_agent_workspace_dir

logger = logging.getLogger(__name__)


@dataclass
class RailExtension:
    """Rail 扩展信息."""

    name: str  # 扩展名称 (文件夹名称)
    class_name: str = "CustomRail"  # Rail 类名 (从 rail.py 中提取)
    enabled: bool = True  # 是否启用
    description: str = ""  # 描述
    priority: int = 50  # 优先级
    source_digest: str = ""  # SHA-256 of the approved source tree

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "class_name": self.class_name,
            "enabled": self.enabled,
            "description": self.description,
            "priority": self.priority,
            "source_digest": self.source_digest,
        }

    @classmethod
    def from_dict(cls, data: dict) -> RailExtension:
        return cls(
            name=data["name"],
            class_name=data.get("class_name", "CustomRail"),
            enabled=data.get("enabled", True),
            description=data.get("description", ""),
            priority=data.get("priority", 50),
            source_digest=data.get("source_digest", ""),
        )


class RailManager:
    """Rail 扩展管理器."""

    _instance = None
    _extensions_dir: Path
    _config_file: Path
    _extensions: dict[str, RailExtension] = {}

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        """初始化 Rail 管理器."""
        if hasattr(self, "_initialized"):
            return

        from jiuwenswarm.common.paths import get_extensions_dir

        self._extensions_dir = get_extensions_dir()
        self._config_file = self._extensions_dir / "extensions_config.json"

        # 确保目录存在
        self._extensions_dir.mkdir(parents=True, exist_ok=True)

        # 加载配置
        self._load_config()

        # 按 agent 跟踪 rail 注册状态: id(agent) -> {"agent", "registered", "instances"}。
        # session-scoped adapter 模式下同一进程存在多个 DeepAgent，注册状态与
        # rail 实例必须按 agent 隔离，否则第二个会话会被全局缓存跳过（issue #3711）。
        self._agent_rail_states: dict[int, dict[str, Any]] = {}
        # DeepAgent 实例引用，用于 register/unregister
        self._agent_instance: Any = None
        self._reload_lock = asyncio.Lock()

        self._initialized = True
        logger.info("[RailManager] 初始化完成，扩展目录: %s", self._extensions_dir)

    def _load_config(self) -> None:
        """从配置文件加载扩展信息.

        单条记录损坏时只跳过该条: 整表清空会让下一次保存把其余有效配置一并
        覆盖丢弃。读取失败（OSError）时磁盘文件保持不动，仅本次按空配置继续；
        内容无法解析时先留存原文，再按空配置继续。
        """
        if not self._config_file.exists():
            self._extensions = {}
            return

        try:
            with open(self._config_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except OSError as e:
            logger.error("[RailManager] 读取配置文件失败，原文件保持不变: %s", e)
            self._extensions = {}
            return
        except ValueError as e:
            logger.error("[RailManager] 配置文件内容无法解析: %s", e)
            self._preserve_unreadable_config()
            self._extensions = {}
            return

        if not isinstance(data, dict):
            logger.error("[RailManager] 配置文件格式无效: 顶层必须是 JSON 对象")
            self._preserve_unreadable_config()
            self._extensions = {}
            return

        extensions: dict[str, RailExtension] = {}
        for name, ext_data in data.items():
            try:
                if not isinstance(ext_data, dict):
                    raise ValueError("扩展记录不是 JSON 对象")
                normalized = {**ext_data, "name": ext_data.get("name", name)}
                extension = RailExtension.from_dict(normalized)
                if name != extension.name:
                    raise ValueError("扩展名称必须与配置键一致")
                if not extension.name.isidentifier() or not extension.name.isascii():
                    raise ValueError("扩展名称必须是有效的英文标识符")
                extensions[name] = extension
            except (KeyError, TypeError, ValueError) as e:
                logger.warning("[RailManager] 跳过无效的扩展配置 '%s': %s", name, e)
        self._extensions = extensions
        logger.info("[RailManager] 加载了 %d 个扩展配置", len(self._extensions))

    def _preserve_unreadable_config(self) -> None:
        """把无法解析的配置文件改名留存，避免后续保存静默覆盖原内容."""
        backup = self._config_file.with_name(self._config_file.name + ".broken")
        try:
            os.replace(self._config_file, backup)
            logger.warning("[RailManager] 已留存无法解析的配置文件: %s", backup)
        except OSError as e:
            logger.warning("[RailManager] 留存无法解析的配置文件失败: %s", e)

    def _save_config(self) -> None:
        """保存扩展信息到配置文件.

        先写同目录临时文件再原子替换，进程中断时不会留下半截配置。
        """
        data = {
            name: ext.to_dict()
            for name, ext in self._extensions.items()
        }
        temp_path = self._config_file.with_name(f".{self._config_file.name}.{uuid4().hex}.tmp")
        try:
            with open(temp_path, "x", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(temp_path, self._config_file)
            logger.debug("[RailManager] 保存配置文件成功")
        except Exception as e:
            logger.error("[RailManager] 保存配置文件失败: %s", e)
            raise
        finally:
            temp_path.unlink(missing_ok=True)

    def list_extensions(self) -> List[dict]:
        """获取所有扩展列表."""
        return [ext.to_dict() for ext in self._extensions.values()]

    def import_extension(self, folder_path: str) -> dict:
        """导入一个新的 Rail 扩展（文件夹结构）.

        Args:
            folder_path: 扩展文件夹路径

        Returns:
            导入的扩展信息

        Raises:
            ValueError: 文件夹名称无效或结构不符合要求
            Exception: 其他错误
        """
        source_path = Path(folder_path).expanduser()
        try:
            source_path = source_path.resolve(strict=True)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValueError("扩展源目录必须存在且可解析") from exc
        if not source_path.is_dir():
            raise ValueError(f"文件夹不存在或不是目录: {folder_path}")
        workspace_root = get_agent_workspace_dir().resolve()
        if workspace_root not in source_path.parents:
            raise ValueError("扩展源目录必须位于当前 agent workspace 内")
        if source_path.name == "extensions" or self._extensions_dir.resolve() in source_path.parents:
            raise ValueError("不能从已安装扩展目录重复导入")
        if source_path == workspace_root:
            raise ValueError("扩展源目录必须是工作区内的独立子目录")
        for path in source_path.rglob("*"):
            if path.is_symlink():
                raise ValueError("扩展源目录不能包含符号链接或特殊文件")
            if path.exists() and not path.is_file() and not path.is_dir():
                raise ValueError("扩展源目录不能包含符号链接或特殊文件")
        if (source_path / "extensions_config.json").exists():
            raise ValueError("扩展源目录不能包含管理器配置文件")

        # 获取文件夹名称
        name = source_path.name

        # 验证文件夹名称是否为有效的英文标识符
        if not name.isidentifier() or not name.isascii():
            raise ValueError(f"文件夹名称 '{name}' 必须是有效的英文标识符")

        # 检查是否已存在
        if name in self._extensions:
            raise ValueError(f"扩展 '{name}' 已存在")

        # 验证文件夹结构：必须包含 rail.py
        plugin_file = source_path / "rail.py"
        if not plugin_file.exists():
            raise ValueError(f"扩展文件夹必须包含 rail.py 文件")

        # 读取并验证 rail.py 内容
        try:
            with open(plugin_file, "r", encoding="utf-8") as f:
                plugin_content = f.read()
            self._validate_rail_file(plugin_content, name)
        except Exception as e:
            logger.error("[RailManager] rail.py 验证失败: %s", e)
            raise ValueError("rail.py 验证失败") from e

        # 复制整个文件夹到扩展目录
        dest_path = self._extensions_dir / name
        try:
            if dest_path.exists():
                shutil.rmtree(dest_path)
            shutil.copytree(source_path, dest_path)
            logger.info("[RailManager] 复制文件夹成功: %s -> %s", source_path, dest_path)
        except Exception as e:
            logger.error("[RailManager] 复制文件夹失败: %s", e)
            raise

        # 创建扩展记录
        class_name = self._extract_class_name(plugin_content, name)
        description = self._extract_description(plugin_content)
        priority = self._extract_priority(plugin_content)

        extension = RailExtension(
            name=name,
            class_name=class_name,
            enabled=False,
            description=description,
            priority=priority,
            source_digest=self._source_digest(dest_path),
        )

        self._extensions[name] = extension
        self._save_config()

        logger.info("[RailManager] 导入扩展成功: %s", name)
        return extension.to_dict()

    @staticmethod
    def _validate_rail_file(file_str: str, name: str) -> None:
        """验证 Rail 文件内容是否有效.

        Args:
            file_str: 文件内容字符串
            name: 扩展名称

        Raises:
            ValueError: 文件内容无效
        """
        for module_name in ("openjiuwen.harness.rails.base", "openjiuwen.core.single_agent.rail.base"):
            if importlib.util.find_spec(module_name) is None:
                raise ValueError("Rail 框架基类模块不可导入")

        tree = ast.parse(file_str, filename=f"{name}.py")
        imported_bases = RailManager._imported_rail_bases(tree)
        if not RailManager._rail_class_names(file_str, imported_bases):
            raise ValueError("文件必须定义继承真实 DeepAgentRail 或 AgentRail 的类")

    @staticmethod
    def _imported_rail_bases(tree: ast.AST) -> set[str]:
        """Collect aliases imported from a verified OpenJiuwen Rail module."""
        imported_bases: set[str] = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            if not RailManager._is_rail_base_module(node.module):
                continue
            for alias in node.names:
                if alias.name in {"DeepAgentRail", "AgentRail"}:
                    imported_bases.add(alias.asname or alias.name)
        return imported_bases

    @staticmethod
    def _is_rail_base_module(module: str | None) -> bool:
        """Return whether imports resolve to the real Rail base package."""
        if module in {"openjiuwen.harness.rails.base", "openjiuwen.core.single_agent.rail.base"}:
            return True
        if module not in {"openjiuwen.harness.rails", "openjiuwen.core.single_agent.rail"}:
            return False
        return importlib.util.find_spec(module) is not None

    @staticmethod
    def _inherits_imported_rail(node: ast.ClassDef, imported_bases: set[str]) -> bool:
        for base in node.bases:
            if isinstance(base, ast.Name) and base.id in imported_bases:
                return True
        return False

    @staticmethod
    def _rail_class_names(file_str: str, imported_bases: set[str] | None = None) -> list[str]:
        tree = ast.parse(file_str)
        imported_bases = imported_bases or set()
        names: list[str] = []
        for node in tree.body:
            if not isinstance(node, ast.ClassDef) or not node.name.endswith("Rail"):
                continue
            if RailManager._inherits_imported_rail(node, imported_bases):
                names.append(node.name)
        return names

    @staticmethod
    def _source_digest(folder: Path) -> str:
        digest = hashlib.sha256()
        for path in sorted(folder.rglob("*")):
            if path.is_symlink():
                raise ValueError("扩展目录不能包含符号链接")
            # Python may regenerate bytecode caches between two agent loads.
            # They are derived runtime artifacts, not approved source content.
            if "__pycache__" in path.relative_to(folder).parts:
                continue
            if path.is_dir():
                continue
            if not path.is_file():
                raise ValueError("扩展目录只能包含普通文件")
            digest.update(path.relative_to(folder).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
        return digest.hexdigest()

    def _verify_installed_source(self, name: str) -> None:
        extension = self._extensions[name]
        if not extension.source_digest:
            raise ValueError(f"扩展 '{name}' 缺少导入完整性记录，请重新导入")
        folder = (self._extensions_dir / name).resolve()
        if folder.parent != self._extensions_dir.resolve() or not folder.is_dir():
            raise ValueError(f"扩展 '{name}' 目录无效")
        if self._source_digest(folder) != extension.source_digest:
            raise ValueError(f"扩展 '{name}' 内容在导入后发生变化，请重新导入")

    @staticmethod
    def _extract_class_name(file_str: str, default_name: str) -> str:
        """Return the statically validated concrete Rail class name."""
        imported_bases = RailManager._imported_rail_bases(ast.parse(file_str))
        matches = RailManager._rail_class_names(file_str, imported_bases)
        if matches:
            return matches[0]
        return default_name.capitalize() + "Rail"

    @staticmethod
    def _extract_description(file_str: str) -> str:
        """从文件内容中提取描述信息.

        Args:
            file_str: 文件内容字符串

        Returns:
            提取到的描述
        """
        import re

        # 尝试匹配类文档字符串
        pattern = r'class\s+\w+Rail[^:]*:\s*"""([^"]*?)"""'
        match = re.search(pattern, file_str)
        if match:
            return match.group(1).strip()

        return ""

    @staticmethod
    def _extract_priority(file_str: str) -> int:
        """从文件内容中提取优先级.

        Args:
            file_str: 文件内容字符串

        Returns:
            提取到的优先级
        """
        import re

        # 尝试匹配 priority: int = XX
        pattern = r'priority\s*:\s*int\s*=\s*(\d+)'
        match = re.search(pattern, file_str)
        if match:
            return int(match.group(1))

        return 50  # 默认优先级

    def get_registered_rail_names(self) -> set[str]:
        """获取所有已注册的 rail 扩展名称集合（跨所有 agent 的并集）.

        Returns:
            已注册的 rail 名称集合的副本
        """
        names: set[str] = set()
        for state in self._agent_rail_states.values():
            names.update(state["registered"])
        return names

    def delete_extension(self, name: str) -> bool:
        """删除一个扩展（整个文件夹）.

        Args:
            name: 扩展名称

        Returns:
            是否删除成功

        Raises:
            ValueError: 扩展不存在
        """
        if name not in self._extensions:
            raise ValueError(f"扩展 '{name}' 不存在")

        # 从所有 agent 的注册状态与实例缓存中移除
        for state in self._agent_rail_states.values():
            state["registered"].discard(name)
            state["instances"].pop(name, None)
        logger.info("[RailManager] 扩展 '%s' 已从所有 agent 的注册状态中移除", name)

        # 删除整个文件夹
        folder_path = (self._extensions_dir / name).resolve()
        if folder_path.parent != self._extensions_dir.resolve():
            raise ValueError(f"扩展 '{name}' 目录无效")
        if folder_path.is_symlink():
            raise ValueError(f"扩展 '{name}' 不能是符号链接")
        if folder_path.exists():
            try:
                if folder_path.is_dir():
                    shutil.rmtree(folder_path)
                else:
                    folder_path.unlink()
            except Exception as e:
                logger.error("[RailManager] 删除文件夹失败: %s", e)
                raise

        # 删除扩展记录
        del self._extensions[name]
        self._save_config()

        logger.info("[RailManager] 删除扩展成功: %s", name)
        return True

    def toggle_extension(self, name: str, enabled: bool) -> dict:
        """切换扩展的启用状态（仅更新配置文件）.

        Args:
            name: 扩展名称
            enabled: 是否启用

        Returns:
            更新后的扩展信息

        Raises:
            ValueError: 扩展不存在
        """
        if name not in self._extensions:
            raise ValueError(f"扩展 '{name}' 不存在")

        if enabled:
            self._verify_installed_source(name)
        self._extensions[name].enabled = enabled
        self._save_config()

        logger.info("[RailManager] 切换扩展状态（配置文件）: %s -> %s", name, enabled)
        return self._extensions[name].to_dict()

    def set_agent_instance(self, agent_instance: Any) -> None:
        """设置 DeepAgent 实例，用于热更新 rail.

        实例更换时清空注册状态：``_registered_rails`` 记录的是"已注册到上一个
        实例"，对新实例不成立。不清空会导致 ``hot_reload_rail`` 误判"已注册"而
        跳过，新实例永远拿不到 rail（例如每个 chat run 创建新 DeepAgent 的场景）。
        """
        if (
            self._agent_instance is not None
            and self._agent_instance is not agent_instance
        ):
            self._registered_rails.clear()
        self._agent_instance = agent_instance
        if agent_instance is not None:
            self._get_agent_state(agent_instance)
        logger.info("[RailManager] DeepAgent 实例已设置")

    def _get_agent_state(self, agent: Any) -> dict[str, Any]:
        """获取（必要时创建）指定 agent 的 rail 注册状态."""
        key = id(agent)
        state = self._agent_rail_states.get(key)
        if state is None:
            # 持有 agent 强引用，保证 id 在被跟踪期间不会被复用
            state = {
                "agent": agent, "registered": set(), "instances": {},
                "lock": asyncio.Lock(), "released": False,
            }
            self._agent_rail_states[key] = state
        return state

    def _current_agent_state(self) -> dict[str, Any]:
        """当前 agent 的 rail 状态；未设置 agent 时使用共享兜底桶."""
        if self._agent_instance is not None:
            return self._get_agent_state(self._agent_instance)
        return self._agent_rail_states.setdefault(
            0, {"agent": None, "registered": set(), "instances": {}}
        )

    def release_agent_state(self, agent: Any) -> None:
        """释放指定 agent 的 rail 注册状态与实例缓存.

        会话 adapter cleanup 时调用，避免跨会话状态泄漏。

        Args:
            agent: 要释放状态的 DeepAgent 实例
        """
        state = self._agent_rail_states.pop(id(agent), None)
        if state is not None:
            state["released"] = True
            logger.debug("[RailManager] 已释放 agent 的 rail 注册状态: %s", id(agent))
        if self._agent_instance is agent:
            self._agent_instance = None

    async def load_rails_for_agent(self, agent: Any) -> None:
        """Track the actual SDK instance and apply the current extension configuration."""
        if agent is None:
            return
        async with self._reload_lock:
            self.set_agent_instance(agent)
            state = self._get_agent_state(agent)
            for extension in list(self._extensions.values()):
                if not extension.enabled:
                    continue
                try:
                    await self._reload_agent_rail(extension.name, True, state)
                except Exception:
                    logger.exception("[RailManager] 用户 Rail 扩展加载失败: %s", extension.name)

    async def toggle_and_reload_rail(self, name: str, enabled: bool) -> dict:
        """Persist a global toggle and await every live SDK instance before acknowledging."""
        async with self._reload_lock:
            extension = self.toggle_extension(name, enabled)
            failures = []
            for state in list(self._agent_rail_states.values()):
                if state["agent"] is None or state.get("released", False):
                    continue
                try:
                    await self._reload_agent_rail(name, enabled, state)
                except Exception:
                    failures.append(id(state["agent"]))
                    logger.exception("[RailManager] 扩展热更新失败: %s agent=%s", name, id(state["agent"]))
            if failures:
                raise RuntimeError(f"Extension '{name}' failed to update {len(failures)} active Agent instance(s)")
            return extension

    async def hot_reload_rail(self, name: str, enabled: bool) -> None:
        """热更新 rail：在当前 agent 实例上注册或注销 rail 实例.

        注册状态与 rail 实例按 agent 隔离：每个 DeepAgent 拥有独立的
        rail 实例（register_rail 时 init 会绑定 agent，实例不可跨 agent 共享）。

        Args:
            name: 扩展名称
            enabled: 是否启用

        Raises:
            ValueError: 扩展不存在或未设置 agent 实例
        """
        if name not in self._extensions:
            raise ValueError(f"扩展 '{name}' 不存在")

        if self._agent_instance is None:
            raise ValueError("DeepAgent 实例未设置，请先调用 set_agent_instance()")

        agent = self._agent_instance
        state = self._get_agent_state(agent)
        await self._reload_agent_rail(name, enabled, state)

    async def _reload_agent_rail(self, name: str, enabled: bool, state: dict[str, Any]) -> None:
        """Serialize one instance's registration without relying on the legacy current pointer."""
        async with state["lock"]:
            if state["released"]:
                return
            agent = state["agent"]

            if enabled:
                if name in state["registered"]:
                    return
                rail_instance = self._load_rail_instance_impl(name, state)
                await agent.register_rail(rail_instance)
                if state["released"]:
                    await agent.unregister_rail(rail_instance)
                    return
                state["registered"].add(name)
                logger.info("[RailManager] 成功注册 rail 扩展: %s", name)
            else:
                if name not in state["registered"]:
                    return
                rail_instance = self._load_rail_instance_impl(name, state)
                await agent.unregister_rail(rail_instance)
                state["registered"].discard(name)
                logger.info("[RailManager] 成功注销 rail 扩展: %s", name)

    def is_rail_registered(self, name: str) -> bool:
        """检查 rail 是否已在任一 agent 上注册."""
        return name in self.get_registered_rail_names()

    def get_extensions(self) -> List[dict]:
        """获取所有扩展列表."""
        return [ext.to_dict() for ext in self._extensions.values()]

    def load_rail_instance(self, name: str) -> Any:
        """动态加载并实例化 Rail（需要扩展已启用）.

        Args:
            name: 扩展名称

        Returns:
            Rail 实例

        Raises:
            ValueError: 扩展不存在或未启用
            Exception: 加载失败
        """
        if name not in self._extensions:
            raise ValueError(f"扩展 '{name}' 不存在")

        extension = self._extensions[name]
        if not extension.enabled:
            raise ValueError(f"扩展 '{name}' 未启用")

        return self._load_rail_instance_impl(name, self._current_agent_state())

    def load_rail_instance_without_enabled_check(self, name: str) -> Any:
        """动态加载并实例化 Rail（不检查启用状态，用于热更新）.

        Args:
            name: 扩展名称

        Returns:
            Rail 实例

        Raises:
            ValueError: 扩展不存在
            Exception: 加载失败
        """
        if name not in self._extensions:
            raise ValueError(f"扩展 '{name}' 不存在")

        return self._load_rail_instance_impl(name, self._current_agent_state())

    def _load_rail_class(self, name: str) -> type:
        """Cache the immutable Rail recipe; each Agent constructs its own Rail."""
        from jiuwenswarm.runtime.kernel import KernelIdentity, ResourceKey, identity_reference, process_kernel
        folder = self._extensions_dir / name
        self._verify_installed_source(name)
        # Local imports can change alongside rail.py. Fingerprint the package,
        # not only the entrypoint, before sharing its class/factory.
        sources = [(str(path.relative_to(folder)), path.read_bytes().hex())
                   for path in sorted(folder.rglob("*.py"))]
        identity = KernelIdentity.for_agent(project_dir=str(folder), work_mode="rail-recipe",
            definition=self._extensions[name].to_dict(), capabilities="rail-class",
            configuration=sources)
        key = ResourceKey(identity, "rail-recipe", name, "", "", identity_reference(sources))
        return process_kernel().recipe(key, lambda: self._load_rail_class_uncached(name, key.recipe))

    def _load_rail_class_uncached(self, name: str, revision: str) -> type:
        extension = self._extensions[name]

        folder_path = self._extensions_dir / name
        plugin_file = folder_path / "rail.py"
        if not plugin_file.exists():
            raise ValueError(f"扩展插件文件 '{name}/rail.py' 不存在")

        try:
            module: Any
            if (folder_path / "__init__.py").exists():
                package_name = f"jiuwenswarm_rail_extension_{name}_{revision[:16]}"
                package_spec = importlib.util.spec_from_file_location(
                    package_name,
                    folder_path / "__init__.py",
                    submodule_search_locations=[str(folder_path)],
                )
                if package_spec is None or package_spec.loader is None:
                    raise ValueError(f"无法加载包规范: {name}")

                package_module = importlib.util.module_from_spec(package_spec)
                sys.modules[package_name] = package_module
                package_spec.loader.exec_module(package_module)

                module_name = f"{package_name}.rail"
                rail_spec = importlib.util.spec_from_file_location(module_name, plugin_file)
                if rail_spec is None or rail_spec.loader is None:
                    raise ValueError(f"无法加载 Rail 模块: {name}")

                module = importlib.util.module_from_spec(rail_spec)
                sys.modules[module_name] = module
                rail_spec.loader.exec_module(module)
            else:
                spec = importlib.util.spec_from_file_location(
                    f"rail_extension_{name}_{revision[:16]}", plugin_file
                )
                if spec is None or spec.loader is None:
                    raise ValueError(f"无法加载模块规范: {name}")

                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

            rail_class = getattr(module, extension.class_name, None)
            if rail_class is None:
                raise ValueError(f"模块中未找到类: {extension.class_name}")

            return rail_class
        except ImportError as e:
            if "attempted relative import with no known parent package" in str(e):
                raise ValueError(
                    f"扩展 '{name}' 使用了相对导入但缺少 __init__.py 文件。"
                    f"请确保扩展文件夹中包含 __init__.py 文件以支持相对导入。"
                ) from e
            raise
        except Exception as e:
            logger.error("[RailManager] 加载 Rail 类失败: %s, 错误: %s", name, e)
            raise

    def _load_rail_instance_impl(self, name: str, state: dict[str, Any]) -> Any:
        """加载 rail 实例的实现（按 agent 缓存，确保同一 agent 的同一 rail 只实例化一次）."""
        if name in state["instances"]:
            logger.debug("[RailManager] 返回缓存的 Rail 实例: %s", name)
            return state["instances"][name]

        self._verify_installed_source(name)
        rail_class = self._load_rail_class(name)
        rail_instance = rail_class()
        state["instances"][name] = rail_instance
        logger.info("[RailManager] 加载并缓存 Rail 实例成功: %s", name)
        return rail_instance

    def create_fresh_rail_instance(self, name: str) -> Any:
        """为 team 子 agent 创建独立的 rail 实例（不使用缓存，每次返回新实例）.

        Args:
            name: 扩展名称

        Returns:
            新的 Rail 实例

        Raises:
            ValueError: 扩展不存在
            Exception: 加载失败
        """
        if name not in self._extensions:
            raise ValueError(f"扩展 '{name}' 不存在")

        self._verify_installed_source(name)
        rail_class = self._load_rail_class(name)
        rail_instance = rail_class()
        logger.debug("[RailManager] 创建新 Rail 实例（team 专用）: %s -> %s", name, rail_instance)
        return rail_instance


def get_rail_manager() -> RailManager:
    """获取 Rail 管理器单例."""
    return RailManager()
