# Windows 从零搭建 Swarm 与 Memory 并验证视频记忆

这份记录针对 Windows x64、个人版 Swarm、内置记忆插件和托管 HTTP 服务。全程使用 PowerShell 7。除非特别说明，命令在同一个 PowerShell 窗口中按顺序执行。每步先检查输出和 `$LASTEXITCODE`。报错、警告或结果与文中不一致时先停下，查阅文末处理记录。

## 1. 准备工具和输入

| 工具 | 本次环境 | 检查命令 |
| --- | --- | --- |
| PowerShell | 7.7.0 | `$PSVersionTable.PSVersion` |
| Git for Windows | 2.55.0 | `git --version` |
| uv | 0.12.11 | `uv --version` |
| Windows CPython | 3.11.16 x64 | `uv python list --only-installed` |
| Node.js / npm | 24.20.0 / 11.19.0 | `node --version` 和 `npm.cmd --version` |
| FFmpeg / FFprobe | 9.0.2，两个程序都需要在 PATH 中 | `ffmpeg -version` 和 `ffprobe -version` |

需要安装工具时，可从 [PowerShell](https://github.com/PowerShell/PowerShell/releases)、[Git](https://git-scm.com/downloads/win)、[uv](https://github.com/astral-sh/uv/releases)、[Node.js](https://nodejs.org/en/download) 和 [FFmpeg](https://ffmpeg.org/download.html) 获取 Windows 版本。关掉旧终端，重新打开 PowerShell，确认工具可用。使用 `uv python install 3.11.16` 可以单独安装指定解释器。

另备两段有权交给模型服务处理的短视频。一段包含清晰的人声，另一段带音轨但无可辨识对白。本次用的是两段 15 秒的 MP4。把视频放在源码和数据目录外，保留原件。准备主模型、视觉模型、ASR 和 Embedding 的服务地址、模型名与各自的 API Key。实际解析会把相应的片段、音频和文本发给提供方，可能计费。请勿把密钥写进仓库、快照、截图或共享日志。

## 2. 新建工作区

本次根目录为 `D:\jw506`。应选择尚不存在的短路径，避免复用历史虚拟环境、包缓存、模型配置和索引，也能降低 Windows 路径过长的风险。如果该目录已存在，请修改第一行，保留原目录。

```powershell
$Root = 'D:\jw506'
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath $Root) { throw '请选择一个不存在的新目录' }
New-Item -ItemType Directory -Path $Root,"$Root\logs","$Root\swarm","$Root\memory","$Root\snapshots"
```

下列变量只对当前窗口及其子进程有效。重开窗口后先设置 `$Root`，再重新执行这一段，不重复创建目录。

```powershell
$env:UV_CACHE_DIR = "$Root\uv-cache"
$env:npm_config_cache = "$Root\npm-cache"
$env:PYTHONUTF8 = '1'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONPATH = $null
$env:PYTHONHOME = $null
$env:VIRTUAL_ENV = $null
$env:JIUWENSWARM_DATA_DIR = "$Root\data"
$env:JIUWENSWARM_CONFIG_DIR = "$Root\data\config"
$env:JIUWENSWARM_HOME = "$Root\home"
```

## 3. 获取包含修复的源码

本次网页测试使用了基于 Swarm `19547a49f`、Memory `3ca35f1a` 的工作树快照。基线本身不含修复。合入后优先使用官方仓库和包含修复的正式发行包。以下源码联调步骤要求两份源码都已通过审查。

先向发布方核对包含 #506 修复的两个完整提交号，保存为本次复现的版本清单。首次执行时按提示粘贴这两个值。不要用分支名、短提交号或现场读取的最新 HEAD 代替。官方仓库尚未包含指定提交时，命令会停止。合入前仅可将仓库地址替换为已审查的本地 Git 仓库路径，仍须使用预先核对过的完整提交号。

```powershell
$SwarmCommit = Read-Host 'Swarm 已审查的 40 位提交号'
$MemoryCommit = Read-Host 'Memory 已审查的 40 位提交号'
function Assert-ReviewedSource([string]$Path, [string]$Commit) {
    if ($Commit -notmatch '^[0-9a-fA-F]{40}$') { throw '需要完整的 40 位提交号' }
    $actual = git -C $Path rev-parse --verify HEAD
    if ($LASTEXITCODE -ne 0 -or $actual -ne $Commit) { throw "提交号不一致 $Path" }
    $changes = git -C $Path status --porcelain
    if ($LASTEXITCODE -ne 0 -or $changes) { throw "源码目录有未提交改动 $Path" }
}
function Get-ReviewedSource([string]$Repo, [string]$Path, [string]$Commit) {
    if ($Commit -notmatch '^[0-9a-fA-F]{40}$') { throw '需要完整的 40 位提交号' }
    git clone --no-checkout -- $Repo $Path
    if ($LASTEXITCODE -ne 0) { throw "下载失败 $Path" }
    git -C $Path switch --detach $Commit
    if ($LASTEXITCODE -ne 0) { throw "无法检出指定版本 $Path" }
    Assert-ReviewedSource $Path $Commit
}
Get-ReviewedSource 'https://gitcode.com/openJiuwen/jiuwenswarm.git' "$Root\swarm" $SwarmCommit
Get-ReviewedSource 'https://gitcode.com/openJiuwen/agent-memory.git' "$Root\memory" $MemoryCommit
git -C "$Root\swarm" archive --format=zip --output="$Root\snapshots\swarm.zip" $SwarmCommit
if ($LASTEXITCODE -ne 0) { throw '生成前端重试用快照失败' }
```

此次 Swarm 锁文件固定 JiuwenMemory 0.2.2，本地 Memory 源码声明 0.2.0。第 6 节的本地覆盖会脱离 Swarm 锁文件对该包及其新增依赖的约束，仅用于隔离联调。如官方锁文件已经包含修复，跳过本地覆盖，直接检查视频接口。

## 4. 安装 Python 运行依赖

```powershell
Set-Location "$Root\swarm"
$Py = Join-Path $env:APPDATA 'uv\python\cpython-3.11-windows-x86_64-none\python.exe'
& $Py --version
Assert-ReviewedSource "$Root\swarm" $SwarmCommit
uv sync --frozen --no-dev --python $Py *> "$Root\logs\uv-sync.log"
$code = $LASTEXITCODE
Get-Content "$Root\logs\uv-sync.log" -Tail 12
Select-String -Path "$Root\logs\uv-sync.log" -Pattern 'warn|error:|failed|fatal:'
if ($code -ne 0) { throw 'Swarm 依赖安装失败' }
```

本机解释器由 uv 管理，若路径不同，用 `uv python list --only-installed` 找到 Windows CPython 3.11.16 的实际路径。这里显式选定解释器，避免误用 MSYS2 中的 MinGW Python。安装过程需要访问 GitCode 及锁文件中记录的 Python 包源。

## 5. 安装网页依赖

前端目录为 `swarm\jiuwenswarm\channels\web\frontend`。这里用锁文件安装，保留仓库原有版本。不要把其他工作区的 `node_modules` 或 `dist` 复制进来。

```powershell
$Front = "$Root\swarm\jiuwenswarm\channels\web\frontend"
Set-Location $Front
npm.cmd ci --no-audit --no-fund *> "$Root\logs\npm-ci.log"
$code = $LASTEXITCODE
Get-Content "$Root\logs\npm-ci.log"
if ($code -ne 0) { throw '网页依赖安装失败' }
```

锁文件中以下 11 个版本带有弃用标记。本次仅为在本地复现原环境，保留锁文件。安装日志出现 `npm warn deprecated` 时逐项核对。其他错误或警告单独处理。

- `@humanwhocodes/config-array@0.13.0`、`@humanwhocodes/object-schema@2.0.3`、`eslint@8.57.1`。
- `fstream@1.0.12`、`glob@7.2.3`、`inflight@1.0.6`、`rimraf@2.7.1`、`rimraf@3.0.2`。
- `lodash.isequal@4.5.0`、`uuid@8.3.2`、`whatwg-encoding@3.1.1`。

### 5.1 仅在遇到相同安装失败时执行

本次首轮 `npm ci` 返回 1。Windows 在执行 `@esbuild\win32-x64\esbuild.exe --version` 时返回 `EBUSY`，随后 npm 清理 `@a2ui\web_core\node_modules` 时返回 `EPERM`。具体占用者未确定。npm 同时提示可升级到 12.2.3，本次保留 11.19.0。

检查原文件是否还在。首轮清理后本机已找不到它，因此改在重装后验证。若文件仍被占用，先关闭正在使用该目录的应用，确认目录可以移动。无需修改系统权限。

```powershell
Test-Path -LiteralPath "$Front\node_modules\@esbuild\win32-x64\esbuild.exe"
Set-Location $Root
$Front = "$Root\swarm\jiuwenswarm\channels\web\frontend"
$Saved = "$Root\frontend-failed-01"
if ((Resolve-Path -LiteralPath $Front).Path -ne "$Root\swarm\jiuwenswarm\channels\web\frontend" -or [IO.Path]::GetFullPath($Saved) -ne "$Root\frontend-failed-01" -or (Test-Path -LiteralPath $Saved)) { throw '请检查备份路径' }
Move-Item -LiteralPath $Front -Destination $Saved
& $Py -c "from zipfile import ZipFile; import sys; z=ZipFile(sys.argv[1]); z.extractall(sys.argv[2],[n for n in z.namelist() if n.startswith('jiuwenswarm/channels/web/frontend/')])" "$Root\snapshots\swarm.zip" "$Root\swarm"
if ($LASTEXITCODE -ne 0 -or !(Test-Path "$Front\package-lock.json") -or (Test-Path "$Front\node_modules")) { throw '前端目录恢复失败' }
Set-Location $Front
npm.cmd ci --no-audit --no-fund *> "$Root\logs\npm-ci2.log"
$code = $LASTEXITCODE
Get-Content "$Root\logs\npm-ci2.log"
if ($code -ne 0) { throw '网页依赖重装失败' }
```

正常安装成功时跳过 5.1。所有路径都回到原来的前端目录后再继续。

## 6. 验证前端依赖并安装本地 Memory

本次第二次安装成功，共新增 810 个包。npm 另提示 `esbuild@0.21.5` 和 `protobufjs@7.6.6` 的 postinstall 脚本不在 `allowScripts` 列表中。本机已确认这两项提示，未修改白名单。以下第一条命令应输出 `0.21.5`。

```powershell
Set-Location $Front
& .\node_modules\@esbuild\win32-x64\esbuild.exe --version
if ($LASTEXITCODE -ne 0) { throw 'esbuild 检查失败' }

Set-Location "$Root\swarm"
Assert-ReviewedSource "$Root\memory" $MemoryCommit
uv pip install --python .\.venv\Scripts\python.exe ..\memory *> "$Root\logs\memory-install.log"
$code = $LASTEXITCODE
Get-Content "$Root\logs\memory-install.log"
if ($code -ne 0) { throw 'Memory 安装失败' }
@'
from importlib.metadata import distribution
from jiuwen_memory_entry.http_server.__main__ import HttpServer
from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import _HttpClient
dist = distribution("jiuwenmemory")
print(dist.version, dist.read_text("direct_url.json"))
assert callable(HttpServer.configure_video_models) and callable(_HttpClient.submit_video)
print("Portal video API OK")
'@ | .\.venv\Scripts\python.exe -
if ($LASTEXITCODE -ne 0) { throw 'Memory 接口检查失败' }
```

本次 Swarm 首次同步安装 272 个包。随后 uv 从本地目录构建 Memory，替换 0.2.2，并按源码声明安装 `json5==0.17.3`、`tomlkit==0.15.3` 和 `zstandard==0.26.0`。后续按声明重新解析时补丁版本可能不同。应看到 `0.2.0`、指向新目录的 `file:///D:/jw506/memory` 和 `Portal video API OK`。若使用其他根目录，检查对应路径。

这一步有意覆盖 Swarm 锁定的版本，仅用于此次联调。后续直接使用 `.venv\Scripts\python.exe`，再次执行 `uv sync` 或会重新同步环境的 `uv run` 可能装回 0.2.2。若发生这种情况，重新执行第 6 节的本地安装和接口检查。

## 7. 构建网页并初始化中文工作区

```powershell
Set-Location $Front
node node_modules/vite/bin/vite.js build *> "$Root\logs\vite-build.log"
$code = $LASTEXITCODE
Select-String "$Root\logs\vite-build.log" -Pattern 'annotation|\(!\)|error|built in'
if ($code -ne 0 -or !(Test-Path .\dist\index.html)) { throw '未生成网页入口' }

Set-Location "$Root\swarm"
$env:Path="$(Resolve-Path .venv/Scripts);$env:Path"
$env:PYTHONPATH="$Root\swarm"
'yes' | .\.venv\Scripts\python.exe -m jiuwenswarm.init_workspace *> "$Root\logs\init.log"
$code = $LASTEXITCODE
Get-Content "$Root\logs\init.log"
if ($code -ne 0) { throw '工作区初始化失败' }
```

本次直接调用仓库依赖中的 Vite 5.4.21 生成生产静态文件。日志显示 7989 个模块转换成功。本地验证保留以下六项警告，不调整依赖和打包阈值。

- Rollup 移除两处位置无法解析的 `@__PURE__` 注释，分别位于 zod 的 `v4/core/regexes.js:74`、`v4/core/util.js:400`。
- `services/webClient.ts`、`stores/teamSliceApply.ts`、`features/rsi/rsiApi.ts` 各有一条静态与动态导入并存的警告，动态导入不会将这些模块单独拆包。
- 部分文件压缩后超过 500 kB。主包约 7.38 MB，gzip 后约 2.17 MB，首次加载可能较慢。

初始化日志应指向 `$Root\data`，本次语言为 `zh`，新增 462 个文件。不要加 `--force`。如上个测试实例仍占用默认端口，此时可继续做离线准备，在第 9 节启动前释放端口。

## 8. 配置记忆插件和四个模型

### 8.1 首次建库前修改新工作区

以下命令只针对这份新生成的模板，执行一次。将默认的 `memory.builtin.jiuwen.mode` 从 `local` 改为 `http`，以复现内置 HTTP 服务的视频接入。将 `memory.builtin.jiuwen.portal.enabled` 设为 `true`，将 `memory.builtin.jiuwen.sdk.globals.embedder_dim` 从 64 改为模型的 1024 维。文件中还有其他同名项，请勿全局替换。Swarm 在启动时会用 `.env` 覆盖进程变量，因此注释掉五行聊天模型占位值。不要对已有配置或已有索引直接执行本段。

```powershell
$configPath = Join-Path $env:JIUWENSWARM_CONFIG_DIR 'config.yaml'
$content = [IO.File]::ReadAllText($configPath)
$mode = '(?m)^(    jiuwen:\r?\n      mode: )local\b[^\r\n]*'
if ([regex]::Matches($content,$mode).Count -ne 1) { throw '请核对内置记忆的 mode 字段' }
$content = $content -replace $mode,'${1}http'
$portal = '(?m)^( +enabled: )false( +# Controls only the Portal page)'
$dim = '(?m)^( +embedder_dim: )64\b'
if ([regex]::Matches($content,$portal).Count -ne 1 -or [regex]::Matches($content,$dim).Count -ne 1) { throw '请核对模板的 portal 和 embedder_dim 字段' }
$content = $content -replace $portal,'$1true$2' -replace $dim,'${1}1024'
[IO.File]::WriteAllText($configPath,$content)
Select-String -Path $configPath -Pattern 'preferred_language:|mode: http|Controls only the Portal page|embedder_dim: 1024'
$dotenv = Join-Path $env:JIUWENSWARM_CONFIG_DIR '.env'
$template = [IO.File]::ReadAllText($dotenv)
$names = '(?m)^(API_BASE|API_KEY|MODEL_NAME|MODEL_PROVIDER|ENDPOINT_PROFILE)='
if ([regex]::Matches($template,$names).Count -ne 5) { throw '请核对 .env 模板' }
[IO.File]::WriteAllText($dotenv,($template -replace $names,'# $1='))
```

### 8.2 准备模型参数

在仓库外手动创建 UTF-8 文件，例如 `D:\private\models.env`，限制文件访问权限。将下面所有占位值替换为实际值。本例使用主模型兼容 OpenAI、视频和音频使用 `token_plan`、向量使用 OpenAI 兼容接口的组合。ASR 使用服务商原生 API 根地址。Embedding 地址填到 `/v1`，不含 `/embeddings`。主模型使用服务商已支持的 HTTPS 地址。不同供应商需匹配自己的协议和模型可用范围。

```dotenv
LLM_MODEL=你的主模型名
LLM_BASE_URL=https://你的主模型域名/v1
LLM_API_KEY=填写主模型密钥
VIDEO_MODEL=你的视频理解模型名
VIDEO_BASE_URL=https://你的视觉服务域名/compatible-mode/v1
VIDEO_API_KEY=填写视觉服务密钥
ASR_MODEL=你的语音识别模型名
ASR_BASE_URL=https://你的音频服务域名/api/v1
ASR_API_KEY=填写音频服务密钥
EMBEDDING_MODEL=BAAI/bge-m3
EMBEDDING_BASE_URL=https://你的向量服务域名/v1
EMBEDDING_API_KEY=填写向量服务密钥
EMBEDDING_DIM=1024
```

本次使用 `deepseek-v4.1-flash-1017`、`qwen3.8-flash`、`qwen-audio-3.1-asr-flash` 和 `BAAI/bge-m3`。启动脚本将聊天模型传给本次进程及子进程。记忆插件会在本地保存自己的四组模型配置，请勿对外分享 `data` 目录。

### 8.3 通过本地 Portal 接口保存配置

在 PowerShell 中先修改 `$ModelsFile` 的路径。以下脚本直接调用本机内置记忆服务，通过一次临时 Portal 会话保存配置，结束后停止临时服务。它只显示状态，不输出密钥。将通用读参代码存入当前 PowerShell 变量，后续启动时也会用到。若重开窗口，重新定义变量即可。

```powershell
Set-Location "$Root\swarm"
$ModelsFile = 'D:\private\models.env'
$ReadModels = @'
from pathlib import Path
from urllib.parse import urlsplit
import sys, os
from dotenv import dotenv_values
v = dotenv_values(sys.argv[1], interpolate=False, encoding="utf-8-sig")
def model(prefix):
    url = (v.get(prefix+'_BASE_URL') or v['BASE_URL']).strip().rstrip('/')
    if prefix == 'EMBEDDING':
        url = url.removesuffix('/embeddings')
    assert url.startswith("https://") and urlsplit(url).netloc
    key = (v.get(prefix+'_API_KEY') or v['API_KEY']).strip()
    name = v[prefix+'_MODEL'].strip()
    assert key and name
    return dict(model=name, base_url=url, api_key=key, no_auth=False)
main = model('LLM')
os.environ.update(MODEL_NAME=main['model'], API_BASE=main['base_url'], API_KEY=main['api_key'],
                  MODEL_PROVIDER='OpenAI', ENDPOINT_PROFILE='openai')
'@
```

下面的脚本针对本次 1024 维、两路 `token_plan` 的方案，显式指定 ASR 协议。输入文件若有 `ASR_PROVIDER` 字段，本脚本不读取该字段。只对新环境执行一次。

```powershell
$ConfigurePortal = @'
import asyncio, httpx
from urllib.parse import parse_qs
from jiuwenswarm.server.runtime import managed_memory_http as m
async def seed():
    host, options=m.bundled_memory_http_config()
    assert int(v['EMBEDDING_DIM']) == 1024
    assert options['sdk']['globals']['embedder_dim']==1024
    assert m._memory_root().resolve().is_relative_to(Path(os.environ['JIUWENSWARM_DATA_DIR']).resolve())
    manager=m.managed_memory_http
    manager.start(host, options)
    try:
        origin=manager.connection_options()['base_url']
        _,url=await m.open_bundled_memory_portal(host)
        token=parse_qs(urlsplit(url).fragment)['access'][0]
        async with httpx.AsyncClient(base_url=origin,trust_env=False,timeout=30) as client:
            client.headers.update({'Origin':origin,'X-Memory-Portal-Browser':'1'})
            r=await client.post('/portal/api/bootstrap',json={'token':token,'embedded':True})
            r.raise_for_status()
            client.headers['X-Memory-Portal-Session']=r.json()['session_token']
            conf=(await client.post('/v1/read_config',json={})).json()
            llm=model('LLM')
            changes={'llm.default.params.llm_'+k:llm[k] for k in ('base_url','model','api_key')}
            r=await client.post('/v1/save_config',json=dict(version=conf['version'],changes=changes,restore=[]))
            print('LLM',r.status_code,bool(r.json().get('applied')))
            r.raise_for_status()
            path='/v1/portal-videos/settings'
            initial=(await client.get(path)).json()
            models={'vision':dict(model('VIDEO'),provider='token_plan'), 'asr':dict(model('ASR'),provider='token_plan'),'embedding':dict(model('EMBEDDING'),provider='openai',local_path='',dimension=1024)}
            r=await client.post(path,json=dict(version=initial['version'],models=models))
            print('media',r.status_code)
            r.raise_for_status()
            print('saved', {k:x['key_configured'] for k,x in r.json()['models'].items()})
    finally:
        manager.stop()
try: asyncio.run(seed())
except Exception as e:
    import traceback
    print(type(e).__name__,[(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(e.__traceback__)[-5:]])
    sys.exit(1)
'@
($ReadModels + "`n" + $ConfigurePortal) | .\.venv\Scripts\python.exe - "$ModelsFile" *> "$Root\logs\portal-init.log"
$code = $LASTEXITCODE
Get-Content "$Root\logs\portal-init.log" | Where-Object { $_ -match '^(LLM |media |saved |\w+Error \[)' }
if ($code -ne 0) { throw 'Portal 初始化失败，请在本机核对 portal-init.log' }
```

本次返回 `LLM 200 True`、`media 200`，`vision`、`asr`、`embedding` 的保存状态都为 `True`。这只能证明配置已保存。模型是否可用还需要通过下面的上传和检索确认。

## 9. 启动网页服务

先执行以下命令确认端口。若显示已有进程，先确认归属，在对应旧实例的环境中执行 `.\.venv\Scripts\python.exe -m jiuwenswarm.start_services --stop default`。不要在新工作区直接停止未知实例。

```powershell
Get-NetTCPConnection -State Listen | Where-Object LocalPort -in 5173,18092,19000,19001,5443 | Select-Object LocalPort,OwningProcess
```

本次停止上轮实例和本轮新实例时命令都返回 1 并显示 `Failed to stop instance`。等待旧启动进程退出后，再次检查原 PID 和端口，确认全部退出并释放端口后才启动。若仍有监听者，先查清进程归属，避免强制结束其他应用。

启动脚本保存到工作区根目录，不含真实密钥。聊天服务所需的值由脚本运行时从外部输入文件读取。命令在 `$Root\swarm` 运行，日志分别写入 `web.out.log` 和 `web.err.log`。

```powershell
Set-Location "$Root\swarm"
$env:Path="$(Resolve-Path .venv/Scripts);$env:Path"
$env:PYTHONPATH="$Root\swarm"
($ReadModels + "`n" + @'
import runpy
sys.argv = ["jiuwenswarm.start_services", "all"]
runpy.run_module("jiuwenswarm.start_services", run_name="__main__", alter_sys=True)
'@) | Set-Content -Encoding utf8 "$Root\launch-swarm.py"
$launcher = "$Root\launch-swarm.py"
$proc = Start-Process -WindowStyle Hidden -FilePath (Resolve-Path .\.venv\Scripts\python.exe).Path `
    -ArgumentList @('-u', ('"' + $launcher + '"'), ('"' + $ModelsFile + '"')) `
    -WorkingDirectory (Get-Location).Path -RedirectStandardOutput "$Root\logs\web.out.log" `
    -RedirectStandardError "$Root\logs\web.err.log" -PassThru
$proc.Id
```

记下启动进程 ID，等待服务就绪后再打开页面。

```powershell
Get-NetTCPConnection -State Listen | Where-Object LocalPort -in 5173,18092,19000,19001,5443 | Select-Object LocalPort,OwningProcess
(Invoke-WebRequest -Uri http://localhost:5173/ -TimeoutSec 10 -NoProxy).StatusCode
```

正常时 5173 对应网页，18092 对应 AgentServer，19000 和 19001 对应 Gateway。本次这四个端口有监听，首页返回 200。未使用 5443。仅有首页 200 还不能判定记忆插件可用。

## 10. 在网页上验证

1. 打开 [本机 WorkSwarm](http://localhost:5173/)，进入个人版。若弹出“配置你的首个模型”，本次已通过进程传入聊天配置，单击“跳过”。
2. 从左侧打开“记忆”。“记忆概览”应显示 0 条有效记忆。若看到旧记录，先核对 `JIUWENSWARM_DATA_DIR` 和正在监听的进程。请勿直接清空旧库。
3. 打开“配置”。按下表核对。主模型可能隐藏字段内容，检查“已保存”标志。不要在截图或日志里展示密钥。页面上应只有这四张模型卡片，无额外的 `video_vision` 卡片。

| 卡片 | 本次提供方 | 核对内容 |
| --- | --- | --- |
| 主模型 | OpenAI 兼容服务 | 提供方、模型名称、服务地址和密钥均已保存 |
| 视频理解 | DashScope Token Plan | 开关开启，模型为 `qwen3.8-flash` |
| 音频处理 | DashScope Token Plan | 开关开启，模型为 `qwen-audio-3.1-asr-flash` |
| Embedding 向量模型 | OpenAI 兼容接口 | `BAAI/bge-m3`，维度为 1024，与索引一致 |

如需手动修改，在对应卡片内选择提供方，填入模型名称、服务地址和密钥，逐张保存。更换向量模型时请使用新的数据目录和匹配的维度，避免旧索引混用。

### 10.1 上传与解析

1. 打开“记忆仓库”，单击“＋ 添加视频”。在系统文件选择器中选中一段有清晰对白的 MP4。核对弹窗内文件名和大小，本次第一段为 `nasdaily-talk-15s.mp4`，约 3.4 MB。
2. 单击“上传视频”。等待“上传完成，正在校验视频…”消失。页面自动切换到“视频记忆”。本次卡片显示总时长 0:15 和“正在解析”。请勿重复提交。只在尚未开始解析且“开始解析”按钮可用时手动触发一次。
3. 先等待第一段生成记忆，再按相同步骤上传另一段带音轨但没有可辨识对白的视频，本次为 `bigbuckbunny-trailer-15s.mp4`。本地预览能播放只证明原视频可用，尚需检查生成的片段、中文内容和语意检索。

可选的素材检查命令如下。将路径替换为自己的文件。输出需要同时出现 `video` 和 `audio`。有音轨不代表一定有人声。

```powershell
$Video = 'D:\private\nasdaily-talk-15s.mp4'
ffprobe -v error -show_entries stream=codec_type,codec_name:format=duration -of json "$Video"
```

若使用其他测试片，请按实际画面和对白设计查询，不要照搬下方关键词。

### 10.2 区分无对白、无音轨和普通请求失败

本次第一段音频请求 HTTP 200，Worker 记录 `ASR completed ... segments=1`。第二段有 15 秒 AAC 音轨，48 kHz、6 声道。受限终端首次执行 FFprobe 提示没有关联应用，使用运行实例的同一用户执行成功。第二段音频请求在 00:49:54 返回 HTTP 400，随后同秒记录：

```text
VideoPipeline: ASR completed path=* segments=0
VideoPipeline: no ASR transcript available; skipping chapter segmentation
VideoPipeline: chapters=1 confidence=low asr_text_length=0
VideoPipeline: using unified ASR-aligned fallback: chapter segmentation_confidence low
```

本次的判断依据是请求结果、同一任务的完成日志及实际安装的源码。日志没有保留原始响应体。定位方法如下。

1. 检查 `$Root\data\logs\runtime\openjiuwen_runtime.log` 中音频请求的状态码和时间，对照 `$Root\data\run\worker-logs\*.stderr.log` 的 ASR 日志。先核对时间和任务，避免把其他请求的 400 混入判断。
2. 打开 `$Root\memory\jiuwen_memory\common\normalizer\normalizer_impl\token_plan_asr.py`。本次源码第 113–130 行只有在 HTTP 400、`code=CLIENT_ERROR`、`message=ASR_RESPONSE_HAVE_NO_WORDS` 三者同时满足时才跳过当前音频块。其他 400 会被抛出。不要忽略所有 400。
3. 同目录 `video_asr.py` 的 `run_video_asr` 会对有音轨的视频调用转写。完全无音轨时不会发出该请求。`video_pipeline.py` 仅在转写返回之后才记录 `ASR completed`。本次请求完成但没有语词，因此跳过依赖转写文本的分章，仍可继续处理画面。不能据此断言音轨静音或音频数据损坏。
4. 有清晰对白的视频也出现零转写时，先核对所选音轨、识别模型、服务地址与协议。如果任务直接失败或没有这条完成日志，按实际错误排查，不按无对白处理。

### 10.3 核对片段和语意检索

1. 视频卡片从“正在解析”变为可点击预览后，打开卡片。检查图片进度、片段时间范围、画面摘要、详细描述、事件主题、事件摘要和标签。若显示“原视频已释放 · 仅保留图片与记忆”，表示服务端不再保留上传的原视频，请保留本机素材。
2. 关闭详情，返回“记忆仓库”，选择“全部记忆”，启用“语意搜索”。在“查找记忆”框输入问题，单击“查找”。先查“穿黑色上衣的主持人去哪个冰雪覆盖的地方旅行？”，应优先返回与格陵兰旅行相关的内容。
3. 清空上一个问题，再查“动画里，巨型兔子和三只小动物发生了什么？”。核对靠前的结果是否来自动画，点击结果检查事件与画面。记录命中来源和排序，避免只看返回数量。两条问题均不需要在聊天框执行。
4. 如需交叉检查，使用启动实例的同一用户在本机执行以下只读查询。仅查看资源状态、标签数、记忆单元数量和错误字段名。片段与记忆单元的数量可能不同。正在解析时 `unit_ids` 为空并不能判定失败。

```powershell
Set-Location "$Root\swarm"
@'
import json, sqlite3, os
from pathlib import Path
root = Path(os.environ["JIUWENSWARM_DATA_DIR"]) / "profile" / "agent"
for db in root.glob(".memory-video-*/resources.db"):
    with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        for (raw,) in conn.execute("SELECT data FROM resources"):
            item = json.loads(raw)
            print(item["name"], {k: v for k, v in item.items() if k.endswith("_state")})
            print("tags", len(item.get("tags", [])), "units", len(item.get("unit_ids", [])))
            print("error fields", [k for k, v in item.items() if "error" in k and v])
'@ | .\.venv\Scripts\python.exe -
```

### 10.4 本轮实测结果

| 项目 | 本次干净环境的记录 |
| --- | --- |
| 初始状态 | 新工作区 0 条有效记忆，四张模型卡片与 1024 维配置可见。 |
| 人声视频 | 网页上传成功。打开详情实测 1 个片段，范围 0:00–0:15，5 张图片。中文画面摘要、详细描述、事件主题、事件摘要和标签可见，主题涉及格陵兰旅行。保留了部分原文对白。 |
| 动画视频 | 无转写的情况下仍生成 1 个 0:00–0:15 片段和 5 张图片，中文摘要描述了兔子与三只啮齿动物出场及拉弓反击。 |
| 交叉核对 | 两段视频均为 `uploaded`、`succeeded`，预览、精灵图和分镜均为 `ready`，原视频状态为 `released`。每段关联 2 个记忆单元，错误字段为空。 |
| 语意搜索 | 两次均返回 4 条结果。第一问前两位依次为格陵兰画面与事件，第二问前两位依次为兔子事件与画面。其他视频也出现在结果中。 |
| 覆盖范围 | 通过 Swarm 网页的记忆插件上传、查看、检索。未通过聊天代理执行文件操作，也未验证代理自主选择工具。 |

## 11. 本次遇到的问题与处理边界

启动时若出现 `Skipping Portal Embedding override`，服务沿用宿主向量配置。到“记忆 → 配置”修正 Embedding 维度，使其与当前索引一致，保存并重启。切勿为消除提示而删除已有索引。若出现 `Retrying built-in memory without video`，先检查文本记忆和 Portal 能否访问。本次启动不加载视频，核对视频和音频配置、媒体目录及访问权限后重启。不要将文本服务正常视为视频验收通过。

| 现象 | 处理和复核 |
| --- | --- |
| uv 在原缓存报拒绝访问，新缓存一度写临时文件失败并重试 | 在新根目录使用独立缓存，以当前有权限的用户执行。重试成功，正式同步未再出现。若重现，先检查目录写权限与文件占用。 |
| uv 枚举 MSYS2 的三个 Python 路径时无法识别 MinGW 构建 | 显式选定 Windows CPython 3.11.16。 |
| 前端安装或构建报错 | 参见第 5 至 7 节。保留失败目录和日志，核对新安装的 esbuild 版本与构建退出码。 |
| 网页日志提示 `gateway not available after 15 seconds` | 首次探测时 Gateway 还在启动。约两秒后出现 19000、19001 监听日志，再核对端口、HTTP 200 和记忆页面。未就绪时不要重复启动实例。 |
| Worker 和 AgentServer 未启用 OTEL 审计 | 本机未接入外部审计，审计事件会丢失。此环境仅用于本地功能验证。 |
| Cron 加载 0 个任务，另有 `TaskScheduler is not running` | 新环境没有定时任务，本次通过网页手动触发。未验证定时调度。 |
| `mcp_stdio` 和 `mcp_streamable-http` 重复注册，Uvicorn 提示 websockets 实现弃用 | 保留锁文件与启动参数，未变更依赖。 |
| Deep、Code 适配器部分 Rail 构建结果为 None | 两者均涉及 `_skill_retrieval_prompt_rail` 和 `_ssas_rail`。Deep 还涉及 `_symphony_graph_evolution_rail`、`_circuit_breaker_rail`，Code 还涉及 `_coding_memory_rail`、`_design_rail`。未测试这些功能。 |
| 权限管理器报告 `unregistered_key`，File Guard 因 `no_workspace_root` 跳过工作区规则 | 限于本机记忆 Portal，不运行会话工具或代理文件操作。不能据此认为工作区文件保护已验证。 |
| `webui.dispatch` 返回 `SCHEMA_ERROR`，`application.presentation` 插槽不被允许 | 本次两次。保留记录，单独验证记忆页的上传和检索。未修复该插槽。 |
| Worker 日志队列满 | 两处输出分别报 `dropped=21` 和 `dropped=23`，不可据此汇总为唯一丢失事件数。用网页和资源库交叉核对。 |
| Supervisor 将 `dispatch_future_settled` 标为 WARNING | 仅当 `ok=True`、`delivered=True`、`code=None` 且 `error` 为空同时满足时计为成功分发。其余情况单独排查。 |
| 受限终端读取本地库报 `unable to open database file` 或拒绝访问 | 使用启动实例的同一用户在本机只读检查该库。无需放宽目录权限。 |

### 11.1 受限终端无法执行 WinGet 的 FFmpeg 时

本机 WinGet 的 `Links\ffprobe.exe` 是符号链接。受限终端调用它出现“没有应用程序与此操作的指定文件有关联”，访问链接目标与直接检查安装目录又报拒绝访问。仅调整 WinGet 目录优先级无法解决。若原命令正常，请跳过本节。

本次在获准读取已安装程序的 PowerShell 中，仅复制本机可信安装的两个工具到允许执行、位于仓库外的新目录。适用于本次独立可执行版。请替换 `$ToolDir`，不要覆盖已有文件。

```powershell
$ErrorActionPreference = 'Stop'
$ToolDir = 'D:\jw506-tools'
if (Test-Path -LiteralPath $ToolDir) { throw '请使用空的新工具路径' }
New-Item -Path $ToolDir -ItemType Directory | Out-Null
foreach ($name in 'ffmpeg.exe','ffprobe.exe') {
    $entry = Get-Item -LiteralPath (Get-Command $name).Source
    $src = if ($entry.LinkType -eq 'SymbolicLink') { $entry.Target } else { $entry.FullName }
    $dst = Join-Path $ToolDir $name
    $before = (Get-FileHash -LiteralPath $src -Algorithm SHA256).Hash
    Copy-Item -LiteralPath $src -Destination $dst
    $after = (Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash
    if ($before -ne $after) { throw "校验失败 $name" }
    Write-Output "$name SHA-256 OK $after"
}
```

回到受限终端，修改工具路径和视频路径后执行以下命令。首次检查误用了 `Get-Command -CommandType Application`，同时返回两个候选路径触发了误报。以下检查只核对实际首选路径。PATH 仅对当前窗口及其子进程有效。新开窗口须重新设置。

```powershell
$ToolDir = 'D:\jw506-tools'
$ErrorActionPreference = 'Stop'
$env:Path = "$ToolDir;$env:Path"
foreach ($name in 'ffmpeg.exe','ffprobe.exe') {
    $actual = (Get-Command $name).Source
    if ($actual -ne (Join-Path $ToolDir $name)) { throw "路径不符 $name" }
    $version = & $name -version
    if ($LASTEXITCODE -ne 0) { throw "无法执行 $name" }
    $version[0]
}
$Video = 'D:\private\bigbuckbunny-trailer-15s.mp4'
ffprobe -v error -select_streams a -show_entries stream=codec_type,codec_name,duration,sample_rate,channels -of json "$Video"
if ($LASTEXITCODE -ne 0) { throw '音轨检查失败' }
ffmpeg -v warning -nostdin -i "$Video" -map 0:a:0 -f null -
if ($LASTEXITCODE -ne 0) { throw '音轨解码失败' }
'Audio decode OK'
```

本次副本校验与受限终端复验均通过。两项版本均为 9.0.2，音轨检查输出 AAC、48000、6 和 15 秒，最后输出 `Audio decode OK`。解码输出到空设备，不生成音频文件。以上音轨参数仅适用于本次动画。

## 12. 停止、重新启动与保留现场

在相同的数据目录和配置环境中执行以下命令，`default` 指本次个人版默认实例。

```powershell
Set-Location "$Root\swarm"
.\.venv\Scripts\python.exe -m jiuwenswarm.start_services --stop default
$stopCode = $LASTEXITCODE
if ($proc -and (Get-Process -Id $proc.Id -ErrorAction SilentlyContinue)) {
    Wait-Process -Id $proc.Id -Timeout 60
}
"stop exit code = $stopCode"
Get-NetTCPConnection -State Listen | Where-Object LocalPort -in 5173,18092,19000,19001,5443 | Select-Object LocalPort,OwningProcess
```

若重开 PowerShell 窗口，先设置 `$Root` 并执行第 2 节的环境变量块，再回到 `$Root\swarm`。重新启动时设置 `$ModelsFile`，确认第 9 节生成的 `launch-swarm.py` 仍在，设置 `PATH` 和 `PYTHONPATH`，从 `$launcher =` 开始执行第 9 节后半段。不要重复初始化、覆盖密钥或重建索引。如需复现完全空的环境，从第 2 节选择另一个新目录。

本地安装与启动日志在 `$Root\logs`，应用日志在 `$Root\data\logs` 和 `$Root\data\run\worker-logs`。再次使用同名日志前先保存需要的记录。应用调试日志可能包含模型配置、会话信息、请求内容和视频数据。仅在本机查看，分享前先去掉密钥、令牌、服务地址和私人内容。
