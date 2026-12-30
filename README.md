# FineReport MCP

在 DSH、Codex 等客户端里制作和修改帆软 FineReport 11.x 报表。支持普通报表（CPT）、大屏（FVS）、主从填报、参数联动、本地教程检索和官方示例检索。

## Windows 安装

[下载 FineReport-MCP.exe](https://github.com/1whitecloud1/FineReportMCP/releases/download/v1.8.0/FineReport-MCP.exe)，在下载目录打开 PowerShell，运行以下命令。只用一个客户端时，删掉另一个 `--client` 选项。

```powershell
.\FineReport-MCP.exe init
.\FineReport-MCP.exe install --client dsh --client codex
```

打开 `%USERPROFILE%\.finereport-mcp\config\.env`，将 `FR_HOME` 设为帆软安装目录，例如 `FR_HOME=D:/FineReport_11.0`，然后重连 MCP。

## 使用示例

默认显示 24 个常用工具。让模型先调用 `fr_plan_task` 描述需求，按任务加载专用工具。客户端未刷新列表时，可用 `fr_tool_help` 查参数，再用 `fr_run_tool` 调用。需要全部 217 个工具时，启动参数用 `serve --profile full`。

- 检查填报表新增行后能否继续计算，按预先登记的工单独立评分。
- 做一张费用报销单，按部门检查预算上限，分别测试刚好用完和超出一元。
- 按达梦 DM8 的 Oracle 兼容模式，检查订单查询中的空串比较。
- 从本机 demo 找一张带斜线表头的交叉表，改用能耗数据，按部门和月份汇总电量。
- 核对大屏总量、分组排名和明细，检查各部门是否超预算，再实测默认选择、点击和翻页。
- 查帆软官方教程，找出 SUMIFS 的用法和原文链接。

[工具清单](src/finereport_mcp/api_contract.json) · [上游项目](https://github.com/HoneybadgerOvO/FineReportMCP) · [MIT 许可](LICENSE)
