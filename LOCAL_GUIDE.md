# FineReport MCP v1.1.0 本机快速使用指南

本机原有 Codex 注册名为 `finereport`。日常工作直接用自然语言描述需求即可。搜索、解析、试算和生成模板均可在后台完成，不需要操作设计器窗口。

## 本版入口与故障定位

工具名或参数不确定时，请先要求 DSH 或 Codex 使用 `fr_tool_help` 核对。查阅[工具使用与纠错指南](TOOL_GUIDE.md)了解本地库和 DBX 的区别、CPT 构建参数及 V001 的处理方式。

本机源码入口 `run_mcp.py` 已接入[官方教程知识库](DOCS_GUIDE.md)。从此入口启动的客户端应看到 179 个工具、5 个资源。首次接入请重新连接 MCP。可用 `fr_list_doc_categories` 查看本地篇数。下列原始发行包保留其发布时的工具清单。

1.1.0 优先使用固定入口 `%USERPROFILE%\.finereport-mcp\bin\finereport-mcp.exe serve`。见[部署与回退](docs/DEPLOYMENT.md)。可用 `version` 核对版本及构建标识，用 `status` 核对客户端注册与教程索引。旧 1.0.0 包中的 155 个工具属于历史版本。

如果只在本地处理副本，显式指定 `FR_BASE_URL=offline://not-authorized`。需要预览时，另在本机受保护配置中核对授权地址和账号，不要把凭据发到对话里。登录页、错误页、无授权、空内容或仅收到网页外壳均不能视作渲染验收通过。没有授权不会自动尝试其他账号。

新环境检测失败先核对 Python 路径、FastMCP 3.4.15、配置文件与模板根目录，再核对 Java/JDK 和原生摘要授权。看到 `P001` 请换未存在的目标，`P002` 重新读取源文件及依赖，`D002` 核对非请求变化，`V001` 先检查输入和结构。不要删掉已有模板重试。

## 0.15–0.18 实例

- “先查销售看板中的事件、明细列名和跳页目标。让地区图表把 area 传给明细表的 region 参数，并用 area 列筛选。另存，不动原件；没有预览授权就只报静态检查。”
- “把内置数据、B2 数据列、区域下拉框、C3 图表一次改好。先预检，返回变更摘要和两个哈希；确认后只另存成一份新 CPT。”
- “按订单号核对两份已导出的数据，把少行、多行、金额合计和按区域的分组合计分别列出。截图不能替代核数。”
- “先检查在线接口是否已配置。没有授权就停止在线查询，不要拿本地表代替。”

[调用示例和配置](DELIVERY_GUIDE.md) · [测试结论](DELIVERY_0.18.0.md)。交付文件必须另配非模板目录；没有在线清单不影响本地功能。

## 第一次使用

在 Codex 新会话中先试这句。

> 用 finereport 检查本机配置，搜索名称或组件里含“销售”的 FVS，列出前五个候选及页面数。只读，不打开设计器。

看到候选后，可以继续要求对指定模板另存修改版。以下三句可直接使用。

- **新建普通报表**　用 FRDemo 的销量表，按地区和产品汇总销量，先核对字段和试算结果。建一张带深蓝标题、表头冻结和千分位格式的 CPT，保存到 `我的报表/地区产品销量.cpt`，然后回读校验。
- **局部修改**　把 `MCP示例/地区销量汇总.cpt` 的 A1 改为“各地区销量对比”，保留合并区域、样式和其他单元格，自动另存下一版，核对数据集没有变化。
- **新建大屏**　以 `MCP示例/区域销售看板_v2.fvs` 为母版，做一张 `我的报表/经营看板.fvs`。先查看组件，把“区域总销量”这个组件的显示文字改成“经营看板”，页面改为“销售分析”，保留图表绑定，另存后检查结构和 SQL。

工具只接受相对 `reportlets` 的路径，建议用 `/` 分隔目录。新建时明确指定输出名，编辑时省略 `output_viewlet` 就会自动生成 `_v2`、`_v3` 等后缀。目标已存在时服务会拒绝覆盖。检查输出路径后，再用设计器打开新文件。原来打开的标签页不会自动切换到新文件。

## 参数、工作表和大屏怎么用

以下三句话中的文件名需要替换为测试目录中的副本，先让助手预检，确认后另存。

- **级联参数**：“列出地区参数的 SQL、公式、链接、图表、事件和我指定的大屏引用。核对省、市、区字典的键值字段及上级占位符，看能否启用省变动清空市和区、市变动清空区。”
- **工作表**：“在明细表第 2 列前插入两列，核对汇总页跨表公式、合并范围、父格和排序。出现不明引用就停止，不要替换为常量。”
- **FVS**：“复制‘总览’成‘区域对照’，只修改副本标题和图表位置。核对两页组件 ID、图表和表格资源是否独立，原页内容不变。”

[参数与工作表指南](STRUCTURE_GUIDE.md) · [大屏组件指南](FVS_GUIDE.md) · [测试、样本分母和未验证项](STRUCTURE_0.14.0.md)

## 确认使用源码入口

源码入口 `D:\FineReportMCP\run_mcp.py`。如现有客户端仍显示旧工具，重新连接并核对 `fr_env_status` 返回 `mcp_version=1.1.0`、工具 179 个、资源 5 个。旧 EXE 不包含这些新功能。请使用已安装依赖的 Python 启动。stdio 窗口等待输入属于正常状态。

- **图表**：先用 `fr_inspect_chart` 指定表和坐标。需要原生图表时用 `fr_create_chart` 或 `fr_edit_chart`，不要把图表 XML 当输入。见[图表指南](CHARTS_GUIDE.md)。
- **填报**：先用 `fr_inspect_writeback` 分表读取，准备离线字段和键声明，再用 `fr_set_writeback` 预检。写回只生成配置，不连接业务库执行提交。检查 `fr_validate_template` 的 `writeback` 和 `fr_validate_writeback` 的每表结果。见[填报指南](WRITEBACK_GUIDE.md)。
- **安全另存**：写操作先传 `dry_run=true`；复核变更后，用返回的 `source_sha256` 作为 `expected_source_sha256` 并选不存在的目标。真实预览仍为 `not_verified`。本机回归与样本差异见[验收记录](CPT_CONFIG_0.11.0.md)。

## CPT 数据列高级属性（v0.9.0）

以下示例请换成实际存在的模板、工作表及字段。

> 只检查“销售明细.cpt”的明细表 B3，列出筛选、汇总、左父格和上父格、排序、结果筛选和未识别的只读节点。再检查数据集 sales 中地区这个字段被哪些列使用，不输出文件。

> 把 B3 改为只统计华东，C3 的汇总由求和改成平均值，其他属性保留。先用 fr_manage_data_column_batch 预检，只显示影响清单。确认后带上预检的 source_sha256，在同一个新文件里另存两处修改。

`dry_run=true` 不生成文件。确认后用相同的 operations，将 `expected_source_sha256` 设为预检返回的 `source_sha256` 并改为 `dry_run=false`。拒绝覆盖、引用不明确或任一处校验失败时，本批不输出。一个属性只传一次，切勿把检查结果中的 `raw_extensions` 当作写入参数。完整参数及授权预览的限制见[数据列高级属性](CPT_ADVANCED_COLUMNS_0.9.0.md)。

## CPT 数据列安全重绑

先用 `fr_inspect_grid` 和 `fr_inspect_cell_properties` 确认 Sheet、block 和坐标。两处的 `data_column` 包含绑定、分组类与函数、父格、扩展方向、过滤、结果、参数、排序、字典和未知节点。只改粗体不要传 `ds_col`；只改已有汇总函数时可直接传 `aggregation`。例如以下是传给 `fr_edit_cpt_grid` 的 **operations**，其中 A3 必须已经是汇总列：

```json
[
  {"op": "set_cell", "sheet": "明细", "block": 0, "coord": "A3", "aggregation": "average"},
  {"op": "set_cell", "sheet": "明细", "block": 0, "coord": "B3", "style": {"bold": true}}
]
```

- 字符串 `"ds1.amount"` 与对象 `{"dataset":"ds1","column":"amount"}`、`{"ds":"ds1","col":"amount"}` 均可。数据集名含点时用对象。切换到汇总用 `"mode":"summary"`；列表和分组用 `list`、`group`，不能带汇总函数。扩展方向由 `expand` 单独指定。
- 汇总选项：`sum` 求和、`count` 计数、`average` 平均、`min` 最小、`max` 最大。未传函数时，旧汇总原样保留；新增汇总且无可继承函数时，返回 `aggregation defaulted to sum`。
- `D002` 查看 `conflict` 的 `reason` 与 `conflicting_fields`。只有能静态确认的列清单及引用才允许迁移，不用生产查询猜列。动态投影、公式条件、参数作用域或未知条件结构无法证明时，先由设计器确认；不要删除过滤来绕过。
- `V001` 查看 `changed_outside_request` 中的 `sheet/block/coord/field/before/after`。例如未请求的 `count → sum` 记为 `D003`。任一项失败均不输出部分文件。对成功结果再读取 `output_viewlet`；对 C02 请修复源模板本身的重叠或悬空父格。
- 若 `.venv` 指向已迁移的 Python，使用匹配主次版本的本机解释器运行 `py -3.12 -B -X utf8 scripts/check_cpt_release.py --project-deps`。它只创建临时测试环境，不修复或替换原 `.venv`。真实预览、授权与正式 MCP 注册需分别核对。
- 在项目根目录运行 `.\.local\venv-1.1\Scripts\python.exe -B -X utf8 scripts/verify_advanced_columns.py --all-bindings`，会先复制样本，再复测过滤树、依赖和普通表及分块内可定位的绑定。只有旧脚本 `verify_data_columns.py` 支持 `--limit 1` 和 `--report <模板库外的新文件.json>`。

## v0.8.0 单元格与悬浮元素

0.8.0 引入的 15 个工具面向 CPT。先用 `fr_inspect_cell_properties`、`fr_inspect_cell_interactions` 或 `fr_list_float_elements` 读取现状。每次修改后把返回的 `output_viewlet` 作为下一步输入。以下要求可以直接发给 Codex。

> 用 finereport 检查 `MCP示例/地区销量汇总.cpt` 里的 A1 和本页悬浮元素。把 A1 的字体改为 14 磅加粗，底边设为深蓝色，保留其他格子的样式。另存、回读，再比较修改前后的审计结果。

> 在刚才返回的新版 CPT 中添加名为“单位提示”的悬浮文本，内容为“单位：件”，宽 140 像素、高 32 像素。另存后列出它的位置和层级，保持原报表不变。

[单元格与悬浮元素指南](CELL_TOOLS_GUIDE.md) 覆盖 15 个工具、13 种填报控件、样式与字典参数、排序、条件和链接。可从头创建一张练习表，再按顺序调用 JSON 示例。只想验证示例时执行 `scripts\smoke_cells.py --registered`，生成的模板都在临时目录。

## v0.7.0 数据集管理

新增 14 个工具。[数据集使用指南](DATASETS_GUIDE.md) 提供设计器菜单对照、参数、关联方式和限制。已有注册继续使用 `run_mcp.py`。如果当前连接仍列出旧工具，重新连接 `finereport` 或新开会话，调用 `fr_env_status` 查看 `mcp_version`。

> 用 finereport 列出 `MCP示例/地区销量汇总.cpt` 里的数据集，预览 `ds` 前 5 行，列出引用它的单元格。只读，不打开设计器。

> 把 `D:\FineReportMCP\imports\预算.xlsx` 第一张表导入为内置数据集“预算”，添加到 `MCP示例/地区销量汇总.cpt` 的新版本里。返回输出文件名，复查字段和前 5 行。

第二个例子需要事先将自己的 Excel 文件放入 `imports`。服务器目录只读本机快照，程序和存储过程只支持配置。每次另存后，下一步使用返回的 `output_viewlet`。

## 本机环境

| 项目 | 当前值 |
|---|---|
| 项目和运行入口 | `D:\FineReportMCP\run_mcp.py` |
| Python | 本次已验证 `py -3.12`（3.12.10）；旧 `.venv` 指向失效的解释器 |
| 图片处理 | 项目虚拟环境中的 Pillow 12.3.0，支持 PNG 和 JPEG 悬浮图片 |
| 设计器 | `D:\FineReport_11.0`，本机版本 11.5.16 |
| Excel 导入目录 | `D:\FineReportMCP\imports`，可通过 `FR_EXCEL_DIR` 指定 |
| 模板根目录 | `D:\FineReport_11.0\webapps\webroot\WEB-INF\reportlets` |
| 新建 CPT 的 XML 版本 | `FR_RELEASE_VERSION=11.5.0`，编辑旧文件保留原版本 |
| 预览服务 | `http://127.0.0.1:8075/webroot/decision` |
| 配置 | `D:\FineReportMCP\.env`，显式环境变量优先，可通过 `FR_MCP_ENV_FILE` 指定其他文件 |

若注册项仍指向失效的 `.venv`，请先按[独立安装](docs/DEPLOYMENT.md)验证新环境，再切换客户端。系统 Python 不一定含有所需依赖。

本机已有注册记录，无需重复添加。以下仅为换电脑或全新建环境的示例，不要覆盖已有配置。使用其他目录时同步修改 `.env` 和注册路径。

```powershell
Set-Location -LiteralPath D:\FineReportMCP
py -3.12 -m venv .local\venv-1.1
.\.local\venv-1.1\Scripts\python.exe -m pip install -e ".[test,db,browser]"
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
codex.cmd mcp get finereport
```

只有确认没有同名服务时才需要注册。

```powershell
codex.cmd mcp add finereport -- 'D:\FineReportMCP\.local\venv-1.1\Scripts\python.exe' -B -X utf8 'D:\FineReportMCP\run_mcp.py'
```

`run_mcp.py` 是 stdio 服务，正常启动后等待客户端请求。若当前会话没有发现工具，先在新会话尝试，再检查 `codex.cmd mcp get finereport` 中的两个绝对路径。要撤销本机注册可执行 `codex.cmd mcp remove finereport`，该命令不删除项目和模板。

## 操作细节

[工具清单](README.md#工具清单179-tools--5-resources) 包含 179 个工具和 5 个只读资源。建议先用 `fr_search_templates` 搜索，然后用 `fr_inspect_template`、`fr_inspect_grid` 或 `fr_inspect_fvs` 核对具体名称。最后用 `fr_validate_template` 检查输出。

### CPT 新建和编辑

`fr_build_cpt` 支持静态表、数据集、单元格、树形表头、参数面板、行列尺寸及页面设置。下面的参数可以创建一张静态报表。

```json
{
  "output_viewlet": "我的报表/工作简报.cpt",
  "spec": {
    "sheet_name": "总览",
    "cells": [
      {"coord": "A1:B1", "text": "工作简报", "style": {"bg": "#153F65", "fg": "#FFFFFF", "bold": true}},
      {"coord": "A2", "text": "项目"},
      {"coord": "B2", "text": "完成情况"}
    ],
    "col_widths": [22, 32],
    "row_heights": [32, 24],
    "page": {"freeze": "A3"}
  }
}
```

`fr_edit_cpt_grid` 支持在一次调用里对不同工作表做多项修改。下面的例子只更新标题和指定行列的尺寸。

```json
{
  "viewlet": "我的报表/工作简报.cpt",
  "sheet": "总览",
  "operations": [
    {"op": "set_cell", "coord": "A1", "text": "月度工作简报"},
    {"op": "set_dimensions", "col_widths": {"B": 42}, "row_heights": {"1": 36}}
  ]
}
```

- `set_cell` 可单独改 `style`，也可以设置 `text`、`formula` 或 `ds_col` 中的一项。数据列写作 `数据集名.字段名`。数据集名称会核对，数据库实际返回的字段还需通过查询确认。
- `sheet` 按名称选择，聚合报表使用从 0 开始的 `block`。`merge` 用 `A1:C1`，`unmerge` 指定左上角。合并与已有单元格冲突时会拦截写入。
- 还支持 `insert_column`、`set_page_layout`、`attach_highlight`、`attach_hyperlink`、`set_chart`。插列后应复核复杂跨表引用。图表可以从 CPT 母版的 `source_viewlet`、`source_sheet`、`source_coord` 复制，用 `binding` 修改维度与度量。

### FVS 母版和组件

`fr_build_fvs` 从现有母版生成新模板 ID。`fr_edit_fvs` 使用 `viewlet` 另存版本。`fr_clone_template` 对 FVS 做原样复制，保留 ID。要创建不同业务看板，优先使用 `fr_build_fvs`。

```json
{
  "source_viewlet": "MCP示例/区域销售看板_v2.fvs",
  "output_viewlet": "我的报表/经营看板.fvs",
  "operations": [
    {"op": "set_page", "name": "销售分析"},
    {"op": "set_widget", "widget": "区域总销量", "text": "经营看板"}
  ]
}
```

- `page` 默认首页，`widget` 和 `page` 均可用 ID 或唯一名称。存在重名时用 ID。富文本只替换 `runs` 里指定的静态片段，不能直接覆盖公式。
- `set_canvas` 调整画布或主题，`set_widget` 修改标题、位置、尺寸、显隐或复用图片，`copy_widget` 复制独立静态标题及图片。暂不支持从空白画布自由绘制所有类型的组件。
- `set_dataset` 修改已有数据集的 SQL，`bind_chart` 按 `index` 更新 `dataset`、`category`、`series`、`values`。当前支持 `MoreNameCDDefinition` 和 `OneValueCDDefinition`。存在预计算信息时建议在设计器重新保存并复核数据。
- FVS 的 `structure_passed` 检查 ZIP、CRC、XML、ID、图表资源和两份存储的一致性。`sql_passed` 检查原有及修改后的 SQL，`passed` 要求两者都通过。`verbose=true` 可看具体规则。其他原有组件的脚本、交互和画面仍需实机复核。

## 数据和预览的边界

- 本机 `FRDemo.script` 从 `WEB-INF\embed\FRDemo` 读取，仅将支持的 PUBLIC 表载入 SQLite 内存快照。BLOB 置空，不读取在线数据库事务日志。使用 `fr_db_probe` 与 `fr_db_dry_run` 可以核对表、字段和样本，试算最多返回 50 行。HSQL 专用语法、动态参数表达式及真实数据连接要在 FineReport 内复核。
- 搜索缓存位于项目 `.cache`，记录模板路径、版本、工作表、数据集名、字段和组件等元数据。没有索引 SQL 正文或结果数据。若缓存与文件不符可用 `refresh=true` 重建。`.env`、缓存与虚拟环境已被 Git 忽略。
- 预览需要本机服务在线且请求具备授权。`fr_preview_check` 对 CPT 可用 `format="csv"`，FVS 用 `format="html"`。返回 `requires_login=true` 时尚未验证实际画面。可由使用者在设计器中手动预览，不要在聊天中发送账号密码或 Cookie。`fr_preview_screenshot` 使用独立无头浏览器，不使用桌面登录状态。

## 历史验证记录（以下命令非本版发布验收；注册入口需另行核准）

v0.8.0 已通过 131 项 pytest 与 22 组无头原生读取和计算检查。注册入口实际调用全部 15 个新工具，练习表的 16 个 JSON 示例也已逐条执行。单元格提示修改回读通过 1,550 份，原有 C02 问题拦截 3 份。4 处可点击排序的结构比对一致。实际排序和点击行为仍需有授权的环境验证。详见[本机验收记录](CELL_TOOLS_GUIDE.md#本机验收记录)。

v0.8.0 复测了原有 14 个数据集工具。本机扫描 2,937 个模板数据集。1,451 个内置表在内存中回写并核对列名、类型及逐行数据通过。2 个原始表列定义不一致，已拒绝推测。详见[数据集验收记录](DATASETS_GUIDE.md#本机验收记录)。

截至 2026 年 12 月 15 日，注册配置可从项目目录以外启动。全量索引 1,553 份 CPT、223 份 FVS，解析错误 0。批量测试把每份模板另存到临时目录。1,550 份 CPT 通过冻结窗格修改和回读，3 份因原有网格语义问题触发 C02 被阻止写入。223 份 FVS 全部通过页面改名、回读及未改动资源的内容比对。上述测试只覆盖指定操作。

推荐查看 `MCP示例/地区销量汇总.cpt` 和 `MCP示例/区域销售看板_v2.fvs`。两者静态检查通过。第一版 `区域销售看板.fvs` 保留母版中的 `SELECT *` 等问题，审计未通过。第二版显式列出六个字段并排除空地区，已在本机快照核对 45 行及分地区查询结果。动态筛选和分页等静态警告仍应结合业务复核。目前本机预览接口返回登录页，尚未确认实际画面和图表联动。

```powershell
.\.local\venv-1.1\Scripts\python.exe -B -X utf8 -m pytest -q --tb=short
.\.local\venv-1.1\Scripts\python.exe -B -X utf8 scripts\smoke_cells.py --registered
.\.local\venv-1.1\Scripts\python.exe -B -X utf8 scripts\verify_cells.py
.\.local\venv-1.1\Scripts\python.exe -B -X utf8 scripts\verify_cell_library.py
.\.local\venv-1.1\Scripts\python.exe -B -X utf8 scripts\smoke_stdio.py
.\.local\venv-1.1\Scripts\python.exe -B -X utf8 scripts\smoke_datasets.py --registered
.\.local\venv-1.1\Scripts\python.exe -B -X utf8 scripts\verify_datasets.py
.\.local\venv-1.1\Scripts\python.exe -B -X utf8 scripts\verify_native.py
.\.local\venv-1.1\Scripts\python.exe -B -X utf8 scripts\verify_library.py cpt
.\.local\venv-1.1\Scripts\python.exe -B -X utf8 scripts\verify_library.py fvs
```

`smoke_stdio.py` 默认检查已有示例。显式添加 `--examples` 才会在 `MCP示例` 下补建缺失的两个推荐文件，不覆盖已有文件。
