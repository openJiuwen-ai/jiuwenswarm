# 技能归档解压缺少条目数/总量/压缩比上限（zip bomb 防护）

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_07 / skill-archive-limits |
| 关联模块 | `jiuwenswarm/server/runtime/skill/skill_manager.py`（`_safe_extract_zip_members_into` / `_safe_extract_tar_to_dir`） |
| 归档日期 | 2026-12-31 |
| 关联 spec | S_03_market-sources-and-distribution.md（安全解压 / N6 / 修改检查单） |
| 发现渠道 | 安全评审（归档解压资源上限缺失） |

## 复现场景

技能可从 ClawHub / SkillNet / Team Skills Hub 等渠道下载 ZIP / TAR 后解压。下载阶段虽有 `max_bytes` 上限，但解压阶段：

- ZIP 仅做 Zip Slip 路径校验，逐条 `read()` 整文件读入内存，无条目数 / 累计字节 / 压缩比限制；
- TAR 仅做路径与链接校验，无条目数与累计大小限制；
- 高压缩比归档（zip bomb / tar.gz bomb）可在解压阶段放大内存与磁盘占用，甚至耗尽资源。

## 根因

`_safe_extract_*` 家族只防路径穿越，未把解压资源消耗纳入安全边界；`_safe_extract_tar_to_dir` 原先还先 `tf.getmembers()` 全量物化成员，导致 tar.gz 在校验前已解压完整数据流。

## 修复口径

- 新增解压预算常量：条目数 ≤ 200、解压总量 ≤ 50 MiB、单条目压缩比 ≤ 100（仅 ZIP 可按 `compress_size` 判定）、拷贝分块 64 KiB；
- ZIP：在构造 `zipfile.ZipFile` 前先解析 EOCD（含 ZIP64）得到中央目录字节区间，再按记录逐条扫描 `PK\x01\x02` 实际计数（不信任可伪造的 EOCD 声明总条目数，与 `zipfile._EndRecData` 的 EOCD 定位口径一致），超条目上限即拒绝，禁止中央目录全量物化后再检查；ZIP64 解析对齐 `zipfile._EndRecData64`：EOCD 前紧邻合法 locator + ZIP64 EOCD 时无条件采用 ZIP64 声明的 `dirsize`/`diroffset`（即使普通 EOCD 字段不是 sentinel），locator 与 ZIP64 EOCD 不紧邻（`reloff` 间隔布局）、多卷、sentinel 却无合法 ZIP64 记录或 `cd_start < 0` 等结构异常一律 `RuntimeError` fail-closed 拒绝；条目数与声明大小前置校验，按块拷贝并累计实际字节，超限抛 `RuntimeError`；
- TAR：解压流外包累计字节预算 reader（覆盖 PAX/GNU 长名元数据头等所有解压字节），以流式 `r|` 读模式逐成员校验条目数，并在取到成员 `size` 后立即累计声明总量与校验，再处理 `.`/`./` 空 `rel.parts`、目录与被跳过成员分支，不再 `getmembers()` 全量物化；拷贝按块累计实际字节；
- 正常技能包（条目 < 200、解压 < 50 MiB、压缩比 < 100）行为不变。

## 拒绝的方案

- 依赖下载阶段 `max_bytes` 兜底：下载限制的是压缩后体积，无法约束解压放大；
- 直接调用 `zf.extractall` / `tf.extractall`：绕过路径校验与预算检查。

## 测试

- `tests/unit_tests/server/test_skill_manager_archive_limits.py`（23 例）：正常 ZIP/TAR/路径解压、带归档注释 ZIP 正常解压、合法 ZIP64（紧邻 EOCD+locator）正常解压、ZIP 超条目 / 超总量 / 超压缩比、ZIP 中央目录实际计数预检拒绝且不构造 `ZipFile`（bytes 与路径两种入口，含伪造 EOCD 总条目数、非 sentinel 普通 EOCD + ZIP64 大目录声明）、ZIP64 EOCD 与 locator 间隔（`reloff` 布局）fail-closed 拒绝（bytes 与路径两种入口）、ZIP 条目与总量恰好等于预算边界、TAR 超条目 / 超总量、tar.gz 超大成员在解压前拒绝且不落盘、TAR PAX 长名元数据头计入解压预算、TAR `.` 成员超预算被拒、TAR 条目数恰好等于预算边界。
