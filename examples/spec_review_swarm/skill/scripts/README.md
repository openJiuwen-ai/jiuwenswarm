# scripts 目录说明

本 Skill 的判定引擎是独立可运行的 Python 工程，位于同包外层的 `specswarm/`（或参赛包内 `specswarm/`），不在本目录内嵌可执行代码，以避免重复维护与许可证混淆。

在本 Skill 被 WorkSwarm / JiuwenSwarm 集群模式加载时，`dependencies.yaml` 声明的七个工具由对应角色按 `workflow.md` 调用。现场复现入口：

```bash
cd specswarm
python main.py              # 端到端运行，产出 6 类产物
python test_specswarm.py    # 44 项严格断言
python verify.py            # 12 项一键自检
python bench.py             # 性能与确定性基线
```

Windows 用户可直接双击 `specswarm/一键复现.bat`。

本目录保留为空目录占位（含本说明文件），发布时如平台要求 scripts/ 非空，可保留本 README 或将上述入口脚本复制进来。
