# FineReport MCP 1.1.0 部署指南

Windows 独立程序适用于本机 stdio。Python wheel 和源码适合需要自选驱动、额外 Python 包或其他操作系统的环境。无需开放 HTTP 端口。服务有 179 个工具和 5 个资源，原有响应格式版本保持 1.0.0。

## 首次安装和迁移

在 Windows PowerShell 中进入可信发行包所在目录，核对发布方提供的 SHA-256。需要 Windows x64 和 .NET Framework 4.x。可先在临时环境中运行 `probe`，它检查 MCP 工具、入参、出参、资源和 SQL 校验。

```powershell
Get-FileHash .\FineReport-MCP.exe -Algorithm SHA256
.\FineReport-MCP.exe version
.\FineReport-MCP.exe probe
.\FineReport-MCP.exe init --from D:\FineReportMCP
.\FineReport-MCP.exe install
$fr = Join-Path $HOME '.finereport-mcp\bin\finereport-mcp.exe'
& $fr doctor
& $fr status
```

全新安装时用 `init` 代替 `init --from`，在用户目录下的 `.finereport-mcp\config\.env` 指定 FR_HOME 或 FR_REPORTLETS_DIR。迁移源应包含旧 .env，导入前请暂停教程更新。程序仅复制不存在的配置、knowledge 和 imports，核对逐文件哈希、SQLite 完整性和全文索引条数。迁移不下载文章。已显式设置的 FR_DOCS_DIR、FR_EXCEL_DIR 和 FR_MCP_ENV_FILE 保持优先，使用自定义目录时请确认路径可用。

安装会把独立包和预先展开的运行环境存入独立版本目录。固定入口使用已展开的 ServiceHost.exe，可省去每次启动时的解包过程。首次安装后，确认模板目录和教程篇数，再执行客户端接入。仅指定实际使用的客户端。可在命令执行后重连服务或重启客户端。

```powershell
& $fr install --client dsh --client codex
& $fr status
```

- Codex 使用用户目录的 `.codex/config.toml`，DSH 使用 `.dsh/profiles/desktop/cordis.patch.yml`。支持桌面端标准配置和现有单行 command、args。遇到重复条目、非标准结构或冲突时会停止，请保留原配置。
- 其他客户端可将 command 设为上述 $fr 的绝对路径，args 设为 `["serve"]`。服务在标准输入上等待请求。双击发行包本身仍可打开传统图形向导，旧的 `--serve`、`--doctor` 入口继续可用。
- 在客户端调用 `fr_env_status` 核对 mcp_version、contract.build、contract.tools 和 contract.resources，再用 `fr_list_doc_categories` 和 `fr_search_docs` 检查实际索引。工具可用性、预览登录和真实数据口径需分开验收。

## 路径和维护

默认用户目录是 `%USERPROFILE%\.finereport-mcp`，首次安装可通过进程环境变量 FR_MCP_HOME 改为其他专用目录。固定入口会自动使用自身上两级目录。请限制这个目录的访问权限，备份可能含有私密配置，不要提交到版本库。

| 位置 | 用途 |
|---|---|
| bin、active、versions | 固定入口、当前版本指针和独立程序副本 |
| config、knowledge、imports | .env、教程全文索引及导入文件 |
| cache、logs、backups | 模板缓存、部署日志、注册前后备份 |

| 命令 | 用途 |
|---|---|
| version / status / doctor | 识别运行构建、部署状态以及 FineReport 环境 |
| probe | 离线核对已注册的工具和资源 |
| docs sync --limit 10 | 按需联网更新部分教程 |
| docs rebuild | 从本地 Markdown 和清单重建索引，请先备份 |
| upgrade 路径 --sha256 摘要 | 校验可信新包的 SHA-256，自检后切换版本 |
| rollback | 有上一版本时切回该版本。首次接入后无上一版本时恢复原客户端注册 |
| uninstall | 恢复受管注册、停用入口并保留配置、版本副本和备份 |

切换只影响新进程。升级前请暂停写入，升级后重新连接。已有报表始终保存在 FineReport 的模板目录。卸载不删除个人资料或自动撤销业务变更。若运行中的入口被 Windows 锁定，停用后可能仍保留文件。升级和回退均限本机，文件哈希应从可信渠道获得。

## 从源码构建

在安装了 uv、Python 3.12 和 Windows .NET Framework 编译器的机器上，从仓库根目录执行下列命令。Windows EXE 通过 PyInstaller 构建，浏览器程序和专有数据库驱动需另行配置。其他系统可以使用 wheel 或源码运行 stdio。

```powershell
$env:UV_PROJECT_ENVIRONMENT = '.local/build-110'
uv sync --locked --all-extras --python 3.12
uv run --no-sync python -m pytest -q tests
uv run --no-sync python scripts/build_candidate.py v1-1-0 --exe
uv run --no-sync python scripts/smoke_release.py .\dist\v1-1-0\FineReport-MCP.exe serve
```

发布目录必须为新目录。仅构建 wheel 可执行 `uv build --wheel`。通过 pip 安装 wheel 后用 `finereport-mcp serve` 启动。使用 Python 包时可显式设置 FR_MCP_HOME 指向已有用户数据。Windows 的 install、upgrade、rollback 和 uninstall 负责管理独立程序，Python 依赖由 uv 或 pip 管理。

包含本地教程索引和演示库 STSCORE 表的 Windows 环境可执行 `python scripts/verify_deployment.py` 验证固定入口。切换后添加 `--registered` 逐个复核 DSH、Codex 的注册命令。验证进程使用独立工作目录并禁用在线预览。

从源码运行旧版 setup 脚本仍可打开配置向导，使用独立的 .local/venv-1.1。开发时不要把 .env、配置备份、模板、截图、索引和用户数据打入发行包。
