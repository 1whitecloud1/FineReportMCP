# FineReport MCP

让 DSH、Codex 等 MCP 客户端在本机查找、制作和检查 FineReport 11.x 报表。支持普通报表（CPT）、大屏（FVS）、数据集与参数联动，也能检索本地帆软官方教程。

**[下载 Windows 独立版](https://github.com/1whitecloud1/FineReportMCP/releases/download/v1.1.0/FineReport-MCP.exe)** · [1.1.0 发布说明与校验值](https://github.com/1whitecloud1/FineReportMCP/releases/tag/v1.1.0) · [工具清单](#工具清单)

## Windows 快速开始

使用 Windows x64 和 .NET Framework 4.x。独立版已包含 Python 运行环境。下载 `FineReport-MCP.exe` 后，在文件所在目录打开 PowerShell。

### 1. 初始化配置

```powershell
Get-FileHash .\FineReport-MCP.exe -Algorithm SHA256
```

先与发布页的 SHA-256 核对。首次安装运行下方命令，再打开 `%USERPROFILE%\.finereport-mcp\config\.env`，将 `FR_HOME` 设为实际的 FineReport 安装目录，例如 `FR_HOME=D:/FineReport_11.0`。

```powershell
.\FineReport-MCP.exe init
```

**已有旧项目时**，跳过上面的 `init`，改用下面的迁移命令。把示例路径换成含有旧 `.env` 的项目目录。迁移会复制配置、教程索引和导入文件，保留原件，跳过已经存在的目标。

```powershell
.\FineReport-MCP.exe init --from D:\FineReportMCP
```

### 2. 安装并检查

```powershell
.\FineReport-MCP.exe install
$fr = Join-Path $HOME '.finereport-mcp\bin\finereport-mcp.exe'
& $fr doctor
& $fr status
```

核对模板目录、演示库和已迁移的教程篇数。现有报表仍保存在 FineReport 的 `reportlets` 目录。

### 3. 接入客户端

```powershell
& $fr install --client dsh --client codex
```

只用一个客户端时，保留相应的 `--client` 参数即可。其他客户端选用 `stdio`，将启动命令设为 `$fr` 对应的绝对路径，参数填 `["serve"]`。接入后重新连接 MCP，调用 `fr_env_status` 检查版本。1.1.0 提供 **179 个工具和 5 个只读资源**。

## 可以这样用

- **做交叉报表**　先查 FRDemo 的 STSCORE 字段，按班级和学生纵向分组，科目横向扩展，显示每科成绩。
- **查教程**　在本地官方教程中检索“下拉复选框 参数联动”，给出操作步骤和原文链接。
- **验收报表**　检查班级和学号联动，试算空选、单选和多选，核对明细、合计与打印分页。列出未验证项。

修改前先读取原模板，另存时使用新文件名。模板路径相对于 `reportlets`。SQL 优先用于取数、关联、过滤和必要的业务计算。展示逻辑优先使用分组、扩展、父子格、数据字典、条件属性和公式。确需保留 `CASE` 时，在每个 `CASE` 后写明业务原因。

## 日常维护

在新的 PowerShell 窗口中先执行 `$fr = Join-Path $HOME '.finereport-mcp\bin\finereport-mcp.exe'`。

| 命令 | 用途 |
|---|---|
| `& $fr version` | 查看版本、构建标识、工具和资源数量 |
| `& $fr status` | 查看客户端接入、安装完整性及教程索引状态 |
| `& $fr probe` | 离线核对工具、资源和 SQL 校验 |
| `& $fr docs sync --limit 10` | 联网同步部分帆软公开教程 |
| `& $fr docs rebuild` | 从已备份的本地 Markdown 和清单重建索引 |
| `& $fr upgrade .\FineReport-MCP.exe --sha256 <摘要>` | 核对新包并切换版本，将占位符换成发布页的完整校验值 |
| `& $fr rollback` | 回退到上一版本，首次接入时可恢复原客户端注册 |
| `& $fr uninstall` | 解除客户端接入，保留个人资料与备份 |

配置、知识库、日志和备份位于 `%USERPROFILE%\.finereport-mcp`。请妥善保管其中的配置和备份。升级或回退后重新连接客户端。独立包不含个人凭据、业务报表、教程正文或 FineReport 运行库。在线预览需要配置可访问的服务和相应权限，离线检查无法验证真实渲染效果。

## 从源码运行

在仓库根目录使用 uv 和 Python 3.12。将 `FR_MCP_HOME` 指向已有配置和知识库的用户目录，或按 `.env.example` 在项目根目录创建 `.env`。

```powershell
uv sync --locked --python 3.12
uv run --no-sync finereport-mcp probe
uv run --no-sync finereport-mcp serve
```

`serve` 会等待客户端通过标准输入发送请求。Windows 上可用 `uv run --no-sync python scripts/build_candidate.py v1-1-0 --exe` 从源码构建独立版，需已安装 .NET Framework 编译器并使用新的输出目录。

## 工具清单

工具参数可通过 `fr_tool_help` 查询。完整接口定义见 [api_contract.json](src/finereport_mcp/api_contract.json)。

<details>
<summary>展开全部 179 个工具和 5 个资源</summary>

| 分类 | 工具 / 资源 | 说明 |
|---|---|---|
| 环境与目录 | `fr_env_status`、`fr_list_templates`、`fr_search_templates` | 检查目录、预览服务、脱敏数据源与门禁状态；列出可用模板 |
| 工具使用帮助 | `fr_tool_help` | 从已注册工具中查找名称、真实参数声明和常用示例，可静态检查拟调用参数 |
| 尺寸与版面 | `fr_convert_units` | 换算物理长度、像素、字符宽及原生字号 |
| 分页检查 | `fr_check_pagination` | 按展开数量、可用纸面和重复区域预估分页 |
| 生产分页 | `fr_set_production_pagination` | 设置网页固定行数、打印页号、顺序、居中、页眉页脚高度 |
| 填报页面 | `fr_set_writeback_page` | 设置离开提示、自动暂存、编辑行、增删行按钮 |
| 参数兼容性 | `fr_check_param_expressions` | 定位占位符、空参及多选表达式问题 |
| 字典质量 | `fr_check_dictionary_quality` | 检查空值、重复键及同名歧义 |
| 精度审计 | `fr_audit_precision` | 按十进制规则逐行重算及比较汇总顺序 |
| 跨报表对账 | `fr_reconcile_reports` | 比较同一快照的键覆盖与金额 |
| 模板对照 | `fr_compare_layout` | 逐项对照本地官方模板的结构、样式与页面设置 |
| 交叉表验收 | `fr_check_crosstab` | 对照 FRDemo 明细数量检查汇总和扩展 |
| 联动与查询检查 | `fr_validate_param_linkage`、`fr_test_param_scenarios`、`fr_validate_sql_simplicity` | 核对控件、事件及多选格式，试算 FRDemo 双层联动，识别写死的交叉表列 |
| 报表业务验收 | `fr_validate_grid_logic`、`fr_validate_requirements`、`fr_preview_verify` | 核对父子格、表样要求以及在线 CSV 的表头、行数和指定列值 |
| 官方教程 | `fr_search_docs`、`fr_read_doc`、`fr_list_doc_categories`、`fr_search_functions`、`fr_update_docs` | 离线全文检索、分段阅读、分类与函数查询，按需联网同步 |
| 模板解析与审计 | `fr_inspect_template`、`fr_validate_template` | 抽取数据集 SQL、参数、控件、JS 事件与参数一致性；一键全量审计 |
| 新建与改写 | `fr_create_cpt_from_sql`、`fr_upsert_param`、`fr_clone_template`、`fr_patch_dataset_sql`、`fr_patch_js_event` | 新建 `.cpt`、同步参数三处一致、克隆与定点替换 SQL/JS（全走门禁且不覆盖原文件） |
| 参数引用与控件 | `fr_inspect_param_panel`、`fr_add_param_widget`、`fr_edit_param_widget`、`fr_delete_param_widget`、`fr_rename_param` | 引用审计、冲突预检与三层改名 |
| 参数联动 | `fr_set_param_dictionary`、`fr_set_param_linkage`、`fr_set_param_layout`、`fr_manage_param_events` | 字典、级联、桌面与移动端配置、控件事件 |
| 工作表与行列 | `fr_manage_sheets`、`fr_insert_rows`、`fr_delete_rows`、`fr_insert_columns`、`fr_delete_columns` | ID、名称、顺序及 A1 依赖重写 |
| 区域与文本 | `fr_copy_range`、`fr_move_range`、`fr_clear_range`、`fr_find_replace` | 显式复制、空白目标移动、局部清理、纯文本查找替换 |
| 子表与聚合报表 | `fr_set_subreport`、`fr_manage_report_blocks`、`fr_set_report_columns` | 既有子表绑定、独立网格分块、普通表分栏 |
| FVS 页面与组件 | `fr_create_blank_fvs`、`fr_manage_fvs_pages`、`fr_add_fvs_widget`、`fr_copy_fvs_widget`、`fr_delete_fvs_widget` | 最小母版、页面与组件树的结构编辑 |
| FVS 布局与资源 | `fr_manage_fvs_groups`、`fr_set_fvs_layout`、`fr_set_fvs_style`、`fr_manage_fvs_resources` | 分组、矩阵位置、样式、图片资源与配置依赖 |
| CPT 网格 | `fr_inspect_grid`、`fr_build_cpt`、`fr_edit_cpt_grid` | 选择工作表或分块，新建或修改内容、格式、布局与图表 |
| 原生图表检查与创建 | `fr_list_chart_types`、`fr_inspect_chart`、`fr_create_chart`、`fr_edit_chart` | 分层检查、创建和局部合并 |
| 图表属性 | `fr_set_chart_data`、`fr_set_chart_style`、`fr_set_chart_axis`、`fr_set_chart_effect`、`fr_manage_chart_events` | 重绑、样式、坐标轴、工具栏、缩放、单元格联动 |
| 填报配置 | `fr_inspect_writeback`、`fr_set_writeback`、`fr_manage_writeback_fields`、`fr_set_writeback_keys`、`fr_set_writeback_type` | 逐表检查、提交器与匹配键配置，不执行写回 |
| 填报验证与事件 | `fr_set_report_validation`、`fr_manage_submit_events`、`fr_validate_writeback` | 数值/非空校验、内置提交任务、静态检查 |
| CPT 数据列 | `fr_inspect_data_column`、`fr_set_data_column`、`fr_set_data_filter`、`fr_set_data_group`、`fr_set_data_sort`、`fr_set_result_filter`、`fr_manage_data_column_batch` | 检查、局部修改、预检并整批另存 |
| 单元格检查 | `fr_inspect_cell_properties`、`fr_inspect_cell_interactions` | 查看内容、样式、父格、依赖、字典、条件与链接 |
| 单元格属性 | `fr_set_cell_properties`、`fr_set_cell_style`、`fr_set_cell_display`、`fr_set_cell_sort` | 设置扩展、打印、自适应、独立边框、形态及多字段排序 |
| 超链接与条件 | `fr_manage_hyperlinks`、`fr_manage_cell_conditions` | 管理报表、网页、JS 链接和有序条件列表 |
| 悬浮元素 | `fr_list_float_elements`、`fr_add_float_element`、`fr_edit_float_element`、`fr_delete_float_element` | 增删改查文本、图片和母版图表，调整位置、绑定与层级 |
| 填报控件 | `fr_set_cell_widget`、`fr_set_widget_dictionary`、`fr_set_widget_validation` | 配置 13 类控件、数据字典、必填、数字和正则校验 |
| FVS 大屏 | `fr_inspect_fvs`、`fr_build_fvs`、`fr_edit_fvs` | 基于母版新建或修改大屏，保留资源，验证 ZIP 和页面结构 |
| 数据集检查 | `fr_list_datasets`、`fr_inspect_dataset`、`fr_check_dataset_dependencies` | 列出模板数据集，检查配置、来源与静态引用 |
| 数据集管理 | `fr_create_dataset`、`fr_update_dataset`、`fr_delete_dataset`、`fr_rename_dataset`、`fr_copy_dataset` | 新建、修改、检查后删除、同步引用改名和跨模板复制 |
| 预览与导入 | `fr_preview_dataset`、`fr_edit_embedded_data`、`fr_import_excel` | 查询样本、编辑内置数据行列，导入或链接 Excel |
| 数据集组合 | `fr_create_relation_dataset`、`fr_create_tree_dataset` | 条件合并、按键关联或构建递归树 |
| 服务器数据集 | `fr_list_server_datasets` | 只读查询本机 FineDB 快照中的名称和类型 |
| 只读数据库 | `fr_schema_columns`、`fr_db_distinct`、`fr_db_probe`、`fr_db_dry_run` | 查字段、本地单列去重、元数据探查及只读试跑。外部连接未取得数据时不得以本地数据代替 |
| 预览验收 | `fr_preview_check`、`fr_preview_screenshot` | 校验预览接口（支持 `token/login` 自动鉴权与 `11300001` 诊断）与可选 Playwright 截图 |
| 交互与明细 | `fr_inspect_fvs_events`、`fr_manage_fvs_events`、`fr_set_fvs_linkage`、`fr_set_fvs_refresh`、`fr_set_fvs_pagination`、`fr_edit_fvs_table`、`fr_validate_fvs_interactions` | 结构化事件、参数、条件、轮播、刷新、私有 .ec 表格 |
| 文件交付 | `fr_export_report`、`fr_export_excel`、`fr_export_pdf`、`fr_export_image`、`fr_export_word`、`fr_batch_export` | 格式核对、内容验证、排他生成 |
| 纸张与打印配置 | `fr_set_print_settings`、`fr_set_header_footer`、`fr_set_watermark` | 只给模板路径即查看，不发送打印任务 |
| 差异与核对 | `fr_diff_template`、`fr_compare_data`、`fr_test_filters`、`fr_validate_formula`、`fr_validate_chart`、`fr_validate_native`、`fr_batch_validate`、`fr_visual_compare` | 静态、结果集、Java、预览和截图证据分别报告 |
| 跨模块另存 | `fr_apply_changeset`、`fr_restore_as_copy` | 统一预检和历史副本恢复 |
| 在线只读 | `fr_list_online_templates`、`fr_get_online_template_params`、`fr_list_online_datasets`、`fr_get_online_dataset_columns`、`fr_run_online_template`、`fr_get_online_dataset_data`、`fr_check_online_connection` | 已核准的查询接口与当前凭据，默认禁用 |
| 平台目录与授权 | `fr_list_platform_folders`、`fr_get_template_mount`、`fr_list_permissions` | 只查可见项目，不修改权限 |
| 调度与版本 | `fr_list_schedules`、`fr_get_schedule_run`、`fr_get_template_versions`、`fr_diff_template_versions` | 查询任务、附件摘要和版本哈希 |
| 本地预检 | `fr_prepare_publish`、`fr_prepare_mount`、`fr_prepare_schedule` | 生成意图与依赖清单，不上传 |
| 分页、页码与手机 | `fr_manage_pagination`、`fr_set_page_numbers`、`fr_manage_mobile_layout` | 独立配置打印区间、页码元素与手机顺序 |
| 子报表与分块 | `fr_inspect_subreports`、`fr_locate_report_block` | 验证绑定图，按原生坐标定位分块 |
| 文件快照 | `fr_probe_file_dataset`、`fr_import_file_dataset` | 只读探查或导入 CSV、TXT、XML、Excel |
| 历史 FRM | `fr_audit_frm`、`fr_diff_frm_to_fvs` | 只读审计和迁移后差异，不转换 |
| 在线资源 | `finereport://online/templates`、`finereport://online/connections`、`finereport://online/datasets` | 只读首屏；分页请用对应工具 |
| 只读资源 | `finereport://env/datasources`、`finereport://templates/catalog` | 脱敏数据源列表与模板目录树 |

</details>

基于 [HoneybadgerOvO/FineReportMCP](https://github.com/HoneybadgerOvO/FineReportMCP) 开发，沿用 [MIT 许可](LICENSE)。
