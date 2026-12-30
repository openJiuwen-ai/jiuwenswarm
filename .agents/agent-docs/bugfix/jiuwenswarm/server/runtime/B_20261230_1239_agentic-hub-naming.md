---
id: B_20261230_1239_agentic-hub-naming
title: Hub 默认地址与名称统一为 Agentic Hub，环境变量改名并兼容旧名
type: B
author: yuzengjie01
author_email: yuzengjie@huawei.com
modules:
  - skill-management
  - enterprise-skills
files:
  - jiuwenswarm/common/hub_env.py
  - jiuwenswarm/server/runtime/marketplace/hub_client.py
  - jiuwenswarm/channels/web/hub_oauth.py
  - jiuwenswarm/common/config_panel/config_set_handlers.py
  - jiuwenswarm/common/config_panel/tui_models_handlers.py
  - jiuwenswarm/server/control/config_service.py
  - jiuwenswarm/dotenv_early.py
  - jiuwenswarm/resources/.env.template
  - docs/zh/AgenticHub接入配置.md
  - docs/en/AgenticHubConfiguration.md
designs: []
design_note: 默认地址、对外名称与环境变量名的对齐调整，旧变量名保持可用，无独立设计。
---

# Hub 默认地址与名称统一为 Agentic Hub 的修复记录

## 现象与根因

Hub 的官方地址是 `https://agentichub.openjiuwen.com`，JiuwenSwarm 的默认地址却仍是 `https://swarmskills.openjiuwen.com`。
界面对同一个 Hub 使用了 TeamSkillsHub、SwarmSkillHub、SkillHub、JiuwenHub 等多个名称，文档又写作 Team Skills Hub 或 Swarm Skills Hub。
环境变量前缀 `TEAM_SKILLS_HUB_*` 与新的名称不一致，直接改名会让已有的 `.env` 和部署注入的配置失效。

用户文档没有说明如何连接 Hub。配置信息文档把命令写作 `/swarmskills`，实际命令是 `/teamskills`；
文档称可以在 Hub 个人中心生成 Token，Hub 仓库中没有找到对应的入口。

根因是 Hub 更名和更换域名时，只改了部分后端默认值，其余默认值、界面文案、文档和环境变量名没有一起调整。
上一次更换域名出现过同类问题，见
[B_20261103_1451_hub-default-url-consistency](../../channels/web/B_20261103_1451_hub-default-url-consistency.md)。

## 关联设计与当前契约

无独立 D。沿用上一次修复确定的约定：后端 `hub_client.DEFAULT_HUB_BASE_URL` 是默认地址的来源，
前端回退常量必须与它相等，由 `skillHubEndpointContract.test.mjs` 校验。企业版发布的鉴权模式要求见
[S_07_skill-publish-mariadb](../../../../specs/jiuwenswarm/server/runtime/S_07_skill-publish-mariadb.md)。

## 修复决策

1. 默认地址统一为 `https://agentichub.openjiuwen.com`，覆盖后端、桌面端、两个技能源扩展的 `config.yaml` 和前端回退常量。
   企业发布拒绝官方 Hub 地址的判断同时包含新旧两个域名。
2. 对外文案统一为 Agentic Hub，包括 Web 中英文资源、TUI 命令说明、设置面板的分组和标签，以及后端返回给用户的错误信息。
3. 环境变量改名为 `AGENTIC_HUB_*`，由 `jiuwenswarm/common/hub_env.py` 的 `hub_env` 统一读取：
   新名称的值非空时优先，否则读取旧名称 `TEAM_SKILLS_HUB_*`。设置面板读取当前值时使用同一规则；
   清空某一项时同时清空旧名称的值，避免旧值继续生效。
4. 部署注入时需要保留的两个环境变量同时登记新旧名称。加载 `.env` 后去掉没有被注入的那一个名称，
   保证部署注入的值不会被 `.env` 里的旧值覆盖。
5. `/teamskills` 命令名、设置项键名 `teamskills_*`、工具名 `skills.swarmskillshub.*` 和代码内部标识符保持不变。
6. 新增中英文接入指南 `docs/zh/AgenticHub接入配置.md` 和 `docs/en/AgenticHubConfiguration.md`，
   并修正现有文档中的旧名称、旧地址和错误描述。

考虑过但没有采用的方案：

- 只认新变量名：以旧名称配置的企业部署在升级后发布会直接不可用。
- 进程启动时把旧名称的值复制到新名称：读取处只能认新名称，运行中修改环境变量和清空设置的情况需要另外处理，改动更大。
- 同时改命令名、设置项键名和工具名：属于对外接口改名，影响已有的文档、脚本和技能，不在本次范围内。

## 回归证据与适用范围

候选版本：分支 `feature/agentic-hub-naming`，基于 develop `2214a24a0e`。
环境：Windows，Python 3.11.4，前端测试复用已有的 `node_modules`。

Python 测试覆盖 Hub 客户端、技能管理、发布、技能源扩展、环境变量加载和设置面板相关的 21 个测试文件或目录。
改动前后使用同一条命令：

- 改动前：1133 通过，44 失败，12 错误。
- 改动后：1146 通过，44 失败，12 错误。失败的 56 个用例与改动前完全相同，均为既有失败。
- 新增用例：`tests/unit_tests/common/test_hub_env.py` 5 个，`tests/unit_tests/common/test_config_panel_hub_env.py` 2 个，
  `tests/unit_tests/test_dotenv_deploy_env.py` 2 个，`test_hub_client.py` 和 `test_asset_publish_context.py` 各 1 个，
  官方 Hub 地址拒绝的参数化用例 2 个。断言默认值的既有用例改为同时清除新旧两个变量名。
- 设置面板和环境变量加载的其余相关测试共 59 个文件，在改动前后各运行一次：改动前 1963 通过，改动后 1964 通过。
  7 个失败或报错的用例两次相同。改动后另有 1 个并发上传用例失败一次，该用例在未改动的 develop 上
  同样间歇失败，它涉及的文件本次没有修改。

前端测试：

- `npm run test:skill-hub-endpoint` 4 个全部通过，其中包含前后端默认地址一致的校验。
- `npm run test:asset-publish-ui` 51 个、`npm run test:i18n-locales` 10 个全部通过。
- `npm run test:skill-install-toast` 和 `tests/agentManagementClient.test.mjs` 各有 1 个失败，改动前同样失败。

`git diff --check` 通过。

未验证的范围：

- 没有在浏览器中实际走通登录和发布，也没有连接自建 Hub 实测。
- 没有运行全量单元测试。
- 旧域名和新域名的站点配置返回一致，两者是否为同一套部署没有核实。
- TUI 的 `/teamskills publish --token` 能否直接用于现网 Hub 取决于令牌换票的支持情况，本次没有验证。

## 防错模式与资料同步

默认地址在前后端各有一份时，继续由契约测试保证两者一致，本次改动后该测试通过。
新增环境变量名称时，读取集中到一个函数，兼容规则只在这一处实现并有对应的单元测试。

已同步的资料：中英文接入指南、配置信息、SwarmSkills、命令表、TUI 使用指南、企业发布存储说明、README、`.env.template` 和 S_07。

## 遗留与后续

- MR !13300 的分支包含相同的文案和默认地址改动，本次按它的措辞对齐。两者后合入的一方需要处理少量行的冲突。
- `skill_toolkits.py` 中的工具描述面向模型，仍写作 TeamSkillsHub，本次没有修改。
- 扩展清单和内部设计文档中的 SkillHub 字样没有修改。
