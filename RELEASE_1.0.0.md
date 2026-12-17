# FineReport MCP 1.0.0 安装、升级和回退

以下入口任选一个。先用临时模板副本和独立配置验证，再决定是否切换现有客户端。不要删除原虚拟环境、变更旧配置或覆盖已有模板。本次交付不自动部署。

## 方式一：Windows EXE

源码仓库不提交 EXE。Windows 用户可在新环境中运行下面的命令生成本地交付文件。请确保能访问 Python 包源，目标目录不能已存在。

```powershell
py -3.12 -B -X utf8 scripts/build_candidate.py v1-0-0-hf1-standalone --exe
```


从本地构建目录 `dist\v1-0-0-hf1-standalone` 选择 `FineReport-MCP.exe`，不要误用上游旧程序。先与构建输出的 SHA-256 核对哈希，把获准的测试副本放进一个新目录，另建本地配置，例如 `D:\FR-Test\offline.env`：

```dotenv
FR_REPORTLETS_DIR=D:/FR-Test/copies
FR_BASE_URL=offline://not-authorized
FR_RELEASE_VERSION=11.5.0
```

不要复制生产凭据。`FR_MCP_ENV_FILE` 指向测试文件；同名进程环境变量优先，测试进程不要继承线上令牌。需要本地原生读取时再提供 `FR_HOME` 和逐个核准的 `FR_NATIVE_TRUSTED_SHA256`。不要批量信任模板库。导出目录应与模板目录分开。

```powershell
Get-FileHash .\dist\v1-0-0-hf1-standalone\FineReport-MCP.exe -Algorithm SHA256
.\dist\v1-0-0-hf1-standalone\FineReport-MCP.exe --doctor --env-file D:\FR-Test\offline.env
```

Codex 注册示例（仅作参考，不要覆盖已有同名段）。`--serve` 使用 stdio，窗口等待请求是正常行为：

```toml
[mcp_servers.finereport]
command = 'D:\FineReportMCP\dist\v1-0-0-hf1-standalone\FineReport-MCP.exe'
args = ["--serve"]
[mcp_servers.finereport.env]
FR_MCP_ENV_FILE = 'D:\FR-Test\offline.env'
FR_BASE_URL = 'offline://not-authorized'
```

## 方式二：Python wheel 或源码

使用新环境安装本机 wheel；下面的命令只适用于未占用的路径，需要能够安装依赖。

```powershell
if (Test-Path .local\fr100) { throw '请改用未占用的环境目录' }
py -3.12 -m venv .local\fr100
$python = '.\.local\fr100\Scripts\python.exe'
& $python -m pip install .\dist\v1-0-0-hf1-standalone\finereport_mcp-1.0.0-py3-none-any.whl
& $python -m pip check
& $python -B -m finereport_mcp.setup_cli --doctor --env-file D:\FR-Test\offline.env
```

客户端将 `command` 改为该解释器的绝对路径，`args=["-B","-m","finereport_mcp.server"]`，保留独立配置。也可将源码包 `finereport-mcp-1.0.0-source.zip` 解压到新目录，运行 `setup.cmd --doctor` 或在全新环境使用 `python -m pip install -e .`。源码安装脚本使用 `.local/venv-1.0`。无参数配置向导可能更改客户端设置，和体检是两回事。外部数据库驱动、Playwright 按需另装。

源码 ZIP 只含本版运行代码、安装入口、两项 Java 读取器源码、指南和空凭据配置示例。工作区配置、历史交接记录、测试夹具和原始模板不打包。回归脚本见完整源码仓库，历史本机验收档案不随仓库发布。需重新构建时在完整项目中运行 `py -3.12 -B -X utf8 scripts/build_candidate.py local-check-1 --exe`（标签仅允许 ASCII 字母、数字和中划线，已存在则拒绝）。

## 升级与回退

1. 保留旧入口与匹配的配置。工作区 `dist\rollback-018-local` 保留 0.18.0 wheel 和源码备份，不含用户凭据。不要让新旧进程同时写同一模板目录。
2. 新版本使用独立配置启动后，检查 `fr_env_status` 的 `mcp_version=1.0.0`，155 个工具、5 个资源、`platform_write=false`。对临时源做一次另存，然后对同一目标重复请求，必须拒绝且原文件不变。参阅[兼容矩阵](COMPATIBILITY_1.0.0.md)。
3. 出现回归，暂停受影响的写入，切回旧入口、旧配置和原始副本。也可以用事先保留的旧 wheel 在另一新环境回退验证。不要用回退覆盖生成文件或自动撤销平台对象。旧版同样不安全时，保持相应入口停用。
4. 客户端需主动重连。本次未更改真实账号、决策平台、用户注册或运行环境。

## 慢速机器或离线依赖已就绪时单独构建 EXE

上面的批量脚本对依赖安装与打包有时间上限。若需单独运行 PyInstaller，请从项目根目录使用独立环境和**未占用的输出目录**，避免覆盖已有文件。需要联网时请使用受信任的 Python 包源。

```powershell
if (Test-Path .local\builder-hf1) { throw '环境已存在，请另选目录' }
if (Test-Path .\dist\hf1-standalone) { throw '目标已存在，请另选目录' }
py -3.12 -m venv .local\builder-hf1
$python = '.\.local\builder-hf1\Scripts\python.exe'
& $python -m pip install ".[build,db]" "pymysql>=1.1,<2"
& $python -B -X utf8 -m PyInstaller --distpath dist/hf1-standalone --workpath build/pyinstaller-hf1 FineReport-MCP.spec
Get-FileHash .\dist\hf1-standalone\FineReport-MCP.exe -Algorithm SHA256
```

启动命令为 `FineReport-MCP.exe --serve`。无需另装 Python，外部帆软服务器、原生读取所需 Java 环境等依赖仍须按所用功能分别配置。
