# FineReport MCP 1.1.0

**Windows 快速部署**　[安装、数据迁移、升级与回退](docs/DEPLOYMENT.md) · [版本记录](CHANGELOG.md) · [工具与参数指南](TOOL_GUIDE.md)

Windows 独立版执行 `FineReport-MCP.exe install --client dsh --client codex` 可将两个客户端接入同一入口。已有配置和教程时，请先按部署指南执行 `init --from`。仓库不包含本地凭据、业务报表、教程正文和 FineReport 运行库。

**Windows / Codex 用户请先读 [本机快速使用指南](LOCAL_GUIDE.md)**。注册名示例为 `finereport`，请用 `fr_env_status` 复核实际加载的版本。可直接在新会话中要求搜索母版、新建 CPT、从空白页或母版新建 FVS 或另存修改版。

本分支基于 [HoneybadgerOvO/FineReportMCP](https://github.com/HoneybadgerOvO/FineReportMCP) 的 `924a02f` 开发，沿用 [MIT 许可](LICENSE)。增强功能使用本仓库源码和独立 Python 环境。上游发布的旧 EXE 不包含这些改动。

> 新手上手与 Antigravity / WorkBuddy / 小e 挂载指南，请见 [完整实战使用教程](USER_GUIDE.md)。

面向 **FineReport 11.x**（兼容设计器本地 `reportlets/` 与内置/测试服决策平台）的 FastMCP Server，内置 SQL/JS/FRM 静态门禁，让 AI 安全接管从「只读查库 → 解析/新建报表 → 参数同步 → 门禁改写 → 预览验收」的完整开发链路。

## 本地稳定核心（1.1.0）

服务使用 stdio。共 **179 个工具、5 个只读资源**，其中 123 个工具为稳定接口，56 个为实验接口。启动后应看到 `mcp_version=1.1.0` 和 `contract.platform_write=false`。响应结构版本 `schema_version` 保持 1.0.0。

### DSH 和 Codex 调用工具

制作或复核 CPT 时，按[参数联动与表样验收指南](AUDIT_GUIDE.md)区分静态检查、只读试算和在线 CSV 验收。工具返回未验证时，保留具体原因。

先让 `fr_tool_help` 核对工具名和参数。查本地字段用 `fr_schema_columns`，查本地去重值用 `fr_db_distinct`。外部 DBX 连接必须由 DBX 服务读取。详见[工具选择、参数预检与纠错示例](TOOL_GUIDE.md)。

普通报表支持[带单位的行高列宽、原生斜线表头、打印分页估算和官方样例对照](LAYOUT_GUIDE.md)。交叉报表交付前请用 `fr_check_crosstab` 检查交叉点的明细数与汇总方式。实操测试可用 [DS 阅卷说明](exercises/DS01/阅卷说明.md)。

进阶盲测可用 [PROD01 分销经营对账](exercises/PROD01/阅卷说明.md)。依次发放商品毛利、区域净销售额和运费复核三张工单，分别核对模板结构、原始导出和交互证据。

### 检索帆软官方教程

用 `fr_search_docs` 查找“下拉复选框 参数联动”，再将结果的 `doc_id` 传给 `fr_read_doc`。函数用法可直接用 `fr_search_functions` 查询。首次同步、增量更新与离线重建见[教程知识库指南](DOCS_GUIDE.md)。本地索引独立于模板缓存，不随分发包发布。

- Windows 独立包、全新安装、保留旧环境与回退见[安装与升级](docs/DEPLOYMENT.md)。
- 支持范围、原生读回和未验证项目：[兼容矩阵](COMPATIBILITY_1.0.0.md)。工具等级与签名见 [API 清单](src/finereport_mcp/api_contract.json)。
- MCP 结构化结果增加 `schema_version`；实际另存模板时追加 `change_set`，含来源、基线、请求、输出哈希和变更类别。旧字段保留，拒绝字符串伪装的布尔值。源版本变化返回 `P002`，不要对旧副本自动重试。

## 复杂报表和文件快照（0.20.0）

新增分页重复区域、页码、移动端布局、主子引用图和聚合分块定位；新增 CSV/TXT/XML/Excel 探查和快照导入。历史 FRM 只做审计与已迁移 FVS 的差异检查，不提供转换器。见[版式与引用](STRUCTURE_GUIDE.md)、[文件快照](DATASETS_GUIDE.md)和[迁移检查](FVS_GUIDE.md)。

## 平台只读和本地预检（0.19.0）

该版 146 个工具、5 个资源。新增 7 个受控查询、3 个完全离线的发布、挂载和调度预检。版本、权限和接口未通过核查时不请求目标数据。**不注册平台写入工具。** 见[接入与预检](PLATFORM_GUIDE.md)。

## 交互、交付与在线只读（0.15.0 → 0.18.0）

当时源码入口 `run_mcp.py` 共 **136 个工具、5 个只读资源**。可直接要求：

- 读取大屏事件引用，让点击地区图表后明细表按地区筛选。保留未知动作，禁止删除仍被引用的组件。
- 调整 CPT 纸张和页眉，批量导出并检查交付文件；登录页、损坏文件或已存在的目标不能算成功。
- 将数据集、网格、参数、图表改动放在一个 ChangeSet，预检后一次另存。核对差异、分组总计、筛选结果和图表数据。
- 仅查询当前凭据有权读取的在线目录与字段。**未配置经过核准的只读接口时返回 unsupported，不访问平台，也不以本地数据冒充。**

见[操作、配置和边界](DELIVERY_GUIDE.md)、[验收与未验证项](DELIVERY_0.18.0.md)。本地源码更新不代表已经部署或真实平台已通过验收。

## 参数面板、工作表与大屏（0.12.0 → 0.14.0）

0.14.0 当时提供 **103 个工具、2 个只读资源**。原 73 项保留，新增 30 项：

- [参数面板与级联](STRUCTURE_GUIDE.md)：9 个工具。检查引用、管理字典和事件、设置三级联动，`fr_upsert_param` 增加分层同步。
- [工作表与区域](STRUCTURE_GUIDE.md)：12 个工具。管理 Sheet、插删行列、移动和按字段复制、原生分栏。聚合块单独处理；子表只重绑已有对象。
- [FVS 页面与组件](FVS_GUIDE.md)：9 个工具。从最小空白页开始，复制页面与组件树，独立维护图表、表格资源、事件目标、布局与分组。

写前可传 `dry_run=true`，核对结果后带 `expected_source_sha256` 指定新目标。SQL、JS、引用或 ZIP 回读失败均不生成文件。**离线通过不代表已验证登录预览**。见[本次验收与限制](STRUCTURE_0.14.0.md)。

## CPT 原生图表与填报配置（0.10.0 → 0.11.0）

该阶段源码注册 **73 个工具、2 个只读资源**。原有 56 个工具保留，新增[原生图表 9 项](CHARTS_GUIDE.md)和[填报配置 8 项](WRITEBACK_GUIDE.md)。支持从零创建十种图表，或按工作表设置内置提交器、字段、匹配键、顺序、校验及主明细关系。先预检，再带源文件哈希另存；不提供真实填报执行接口。

用 `run_mcp.py` 重启源码服务后检查 `fr_env_status` 的版本。已有进程和独立 EXE 不会自动更新。原生库读取通过不等于授权预览或提交验证。详见[验收记录](CPT_CONFIG_0.11.0.md)。

## CPT 数据列高级属性（0.9.0）

该版新增 7 个工具。先用 `fr_inspect_data_column` 查条件、分组、排序、结果筛选和未知扩展；修改多项时，先用 `fr_manage_data_column_batch(dry_run=true)` 查影响，再带源文件哈希一次另存。字段改名或删除前，可用 `fr_check_dataset_dependencies` 的 `column` 参数查受影响的位置。仅支持有证据的静态引用，不执行传入的表达式。

[使用示例、验证记录与边界](CPT_ADVANCED_COLUMNS_0.9.0.md)。静态通过不代表设计器排序和真实预览已验证。已有进程或独立 EXE 不会随源码自动更新。

## CPT 数据列重绑与保存前检查（0.8.1 → 0.8.2）

`fr_edit_cpt_grid` 的 `set_cell` 支持 `ds_col` 字符串和对象、独立的 `mode` / `aggregation` / `expand`。重绑不再重建旧数据列：未要求变更的筛选、参数、结果集、排序、校验和未知节点保留。汇总可选 `sum/count/average/min/max`；已有汇总沿用原函数。仅新建或首次进入汇总且没有可继承函数时，默认求和并返回警告。

`fr_inspect_grid` 和 `fr_inspect_cell_properties` 共用 `data_column`。数据列过滤看 `data_column.filter`，条件样式仍看 `conditions` / `has_highlight`。换字段或数据集且无法证明原条件仍有效时返回 `D002`。保存前按工作表、分块、单元格和字段核对源文件与序列化候选；发现请求外差异返回 `V001`，整批不输出，汇总漂移另标 `D003`。原 C02、SQL、JS、XML、拒绝覆盖及原子另存门禁不变。

详见[本机示例](LOCAL_GUIDE.md#cpt-数据列安全重绑)与[复测记录](CPT_DATA_COLUMNS_RETEST_2026-12-16.md)。

## 核心特性

1. **防覆盖、防破坏**：所有写操作默认生成带版本号的新文件（如 `sales_v2.cpt`），不覆盖原版文件，防止与设计器内存打开中的模板产生冲突；CPT/FRM 按 UTF-8 无 BOM 和 LF 写入。FVS 保持 ZIP 容器并回读检查。
2. **零外部依赖的内置门禁**：包内直接内置 `SQL`（S01–S12，支持 `dataset` / `writeback` / `proc` 与 `${if(...)}` 动态参数）、`JS`（J01–J11，含可选 `node --check`、`frm` 误用 `contentPane.` 告警）及 `.frm` 校验规则，FAIL 直接阻断落盘。若环境额外配置了 `FR_FRM_SKILL_DIR`，可联动更细粒度的 `.frm` 门禁。
3. **从 SQL 一键生成 `.cpt` 与三处参数同步**：支持通过 `fr_create_cpt_from_sql` 从零生成标准可预览 `.cpt` 报表，以及通过 `fr_upsert_param` 同步更新数据集参数、模板参数与参数面板控件。
4. **只读探库与试跑**：`fr_db_probe` 与 `fr_db_dry_run` 仅允许 `SELECT/WITH/PRAGMA` 等只读语句，SQLite 使用 `?mode=ro` 只读打开；读取 `finedb` 时自动屏蔽用户名、密码等凭据字段。
5. **路径安全边界**：所有 `viewlet` 操作严格限制在 `FR_REPORTLETS_DIR` 目录内，拒绝 `..` 路径穿越。
6. **模板数据集管理**　v0.7.0 新增 14 个工具，支持查询、内置表、Excel、树、关联、跨模板复制与静态依赖检查。程序和存储过程只读写配置。服务器目录来自本机快照。参见[数据集使用指南](DATASETS_GUIDE.md)。
7. **CPT 单元格与悬浮元素**　v0.8.0 新增 15 个工具，可检查引用、调整扩展与样式、设置排序、配置 13 类控件、条件和链接、管理悬浮元素。[中文使用指南](CELL_TOOLS_GUIDE.md) 提供完整参数、设计器功能对照和可连续执行的 JSON 示例。

[生产报表验收与页面配置指南](PRODUCTION_GUIDE.md) 包含同键对账、金额精度、字典歧义及分页和填报示例。

## 工具清单（179 Tools + 5 Resources）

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
| [联动与查询检查](AUDIT_GUIDE.md) | `fr_validate_param_linkage`、`fr_test_param_scenarios`、`fr_validate_sql_simplicity` | 核对控件、事件及多选格式，试算 FRDemo 双层联动，识别写死的交叉表列 |
| [报表业务验收](AUDIT_GUIDE.md) | `fr_validate_grid_logic`、`fr_validate_requirements`、`fr_preview_verify` | 核对父子格、表样要求以及在线 CSV 的表头、行数和指定列值 |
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
| [交互与明细](DELIVERY_GUIDE.md) | `fr_inspect_fvs_events`、`fr_manage_fvs_events`、`fr_set_fvs_linkage`、`fr_set_fvs_refresh`、`fr_set_fvs_pagination`、`fr_edit_fvs_table`、`fr_validate_fvs_interactions` | 结构化事件、参数、条件、轮播、刷新、私有 .ec 表格 |
| [文件交付](DELIVERY_GUIDE.md) | `fr_export_report`、`fr_export_excel`、`fr_export_pdf`、`fr_export_image`、`fr_export_word`、`fr_batch_export` | 格式核对、内容验证、排他生成 |
| 纸张与打印配置 | `fr_set_print_settings`、`fr_set_header_footer`、`fr_set_watermark` | 只给模板路径即查看，不发送打印任务 |
| 差异与核对 | `fr_diff_template`、`fr_compare_data`、`fr_test_filters`、`fr_validate_formula`、`fr_validate_chart`、`fr_validate_native`、`fr_batch_validate`、`fr_visual_compare` | 静态、结果集、Java、预览和截图证据分别报告 |
| 跨模块另存 | `fr_apply_changeset`、`fr_restore_as_copy` | 统一预检和历史副本恢复 |
| [在线只读](DELIVERY_GUIDE.md) | `fr_list_online_templates`、`fr_get_online_template_params`、`fr_list_online_datasets`、`fr_get_online_dataset_columns`、`fr_run_online_template`、`fr_get_online_dataset_data`、`fr_check_online_connection` | 已核准的查询接口与当前凭据，默认禁用 |
| 平台目录与授权 | `fr_list_platform_folders`、`fr_get_template_mount`、`fr_list_permissions` | 只查可见项目，不修改权限 |
| 调度与版本 | `fr_list_schedules`、`fr_get_schedule_run`、`fr_get_template_versions`、`fr_diff_template_versions` | 查询任务、附件摘要和版本哈希 |
| 本地预检 | `fr_prepare_publish`、`fr_prepare_mount`、`fr_prepare_schedule` | 生成意图与依赖清单，不上传 |
| 分页、页码与手机 | `fr_manage_pagination`、`fr_set_page_numbers`、`fr_manage_mobile_layout` | 独立配置打印区间、页码元素与手机顺序 |
| 子报表与分块 | `fr_inspect_subreports`、`fr_locate_report_block` | 验证绑定图，按原生坐标定位分块 |
| 文件快照 | `fr_probe_file_dataset`、`fr_import_file_dataset` | 只读探查或导入 CSV、TXT、XML、Excel |
| 历史 FRM | `fr_audit_frm`、`fr_diff_frm_to_fvs` | 只读审计和迁移后差异，不转换 |
| 在线资源 | `finereport://online/templates`、`finereport://online/connections`、`finereport://online/datasets` | 只读首屏；分页请用对应工具 |
| 只读资源 | `finereport://env/datasources`、`finereport://templates/catalog` | 脱敏数据源列表与模板目录树 |

## 其他客户端安装与配置

### 方式一：Windows 1.1.0 独立版 EXE

从本次本地构建目录 `dist/v1-1-0/` 选取 **`FineReport-MCP.exe`**（单文件可执行程序，同时内置图形配置向导与 STDIO MCP 服务）：

1. **直接双击运行 `FineReport-MCP.exe`**，弹出中文可视化配置界面；
2. 点击「浏览...」选择 FineReport 安装目录（自动识别 `reportlets` 模板目录与 `FRDemo.db`），按需填写决策平台账号或外部只读 DSN；
3. 勾选目标客户端（支持 **Antigravity** / **WorkBuddy** / **Claude Desktop**），点击 **「一键保存并挂载」**（写入前自动备份原配置，保留已有其他 MCP；使用「小e」等其他客户端可点「复制通用 JSON」）。

> 在已安装客户端后刷新或重启 MCP 服务即可开始使用。该独立版内置双模入口：双击无参数启动界面，客户端调用时自动以 `FineReport-MCP.exe --serve` 拉起 STDIO MCP 服务，无需本机配置 Python。

### 方式二：源码双击启动（Windows `setup.cmd`）

如果你克隆了本仓库且本机装有 Python 3.10+，直接**双击根目录的 `setup.cmd`** 即可（无需手动敲 PowerShell 命令，也不会被执行策略拦截）：

- 自动探测本机 Python 3.10+ 并创建隔离的 `.local/venv-1.1` 虚拟环境；
- 自动安装 `finereport-mcp` 依赖；
- 弹出同样的**中文图形配置界面**，点选目录后一键保存并挂载。

### 方式三：命令行一键脚本与手动配置

适合习惯终端或在 macOS / Linux 上部署的用户：

```powershell
# Windows (PowerShell)
.\setup.ps1
# 可选：同时安装外部数据库驱动或 Playwright 截图依赖
# .\setup.ps1 -WithDb -WithBrowser
```

```bash
# macOS / Linux
./setup.sh
# 可选：./setup.sh --with-db --with-browser
```

已在 Python 环境安装过本包时，也可直接调用：

```bash
finereport-mcp-gui                   # 启动图形配置界面
finereport-mcp-setup                 # 命令行交互向导
finereport-mcp-setup --doctor        # 仅运行环境体检（不修改任何文件）
```

手动安装本分支时可用：

```bash
# 手动安装（Python >= 3.10）
pip install -e .
# 可选增强：pip install -e ".[db,browser]"
```

手动配置 `.env` 时复制 `.env.example` 为 `.env`：

```dotenv
FR_HOME=<FR_HOME>
FR_REPORTLETS_DIR=<FR_HOME>/webapps/webroot/WEB-INF/reportlets
FR_RELEASE_VERSION=11.5.0
FR_EXCEL_DIR=<DIR>/imports
FR_BASE_URL=http://localhost:8075/webroot/decision
```

> 若目标决策平台开启了登录验证，可在 `.env` 或环境变量中提供只读服务账号 `FR_USERNAME` / `FR_PASSWORD`；如需试跑外部数据库（MySQL / PostgreSQL / SQL Server / Oracle），配置只读连接串 `FR_READONLY_DSN`。凭据仅在内存中读取，绝不写入任何模板或日志。

## MCP 客户端配置示例

独立版 `FineReport-MCP.exe`（免 Python）：

```json
{
  "mcpServers": {
    "finereport": {
      "command": "<PATH_TO_FineReport-MCP.exe>",
      "args": ["--serve"],
      "env": {
        "PYTHONIOENCODING": "utf-8",
        "FR_MCP_ENV_FILE": "<DIR>/.env"
      }
    }
  }
}
```

源码 / Python 环境版：

```json
{
  "mcpServers": {
    "finereport": {
      "command": "<PYTHON_PATH>",
      "args": ["-B", "-m", "finereport_mcp.server"],
      "env": {
        "PYTHONIOENCODING": "utf-8",
        "FR_MCP_ENV_FILE": "<DIR>/.env"
      }
    }
  }
}
```

## 运行测试

1.0.0 在完整开发工作区执行（源码安装 ZIP 不含样本、历史报告、测试夹具或工作区配置）。使用已正确安装依赖的 Python 执行 `python -B -X utf8 scripts/check_cpt_release.py`。本机旧环境入口失效时，可复用匹配的依赖，使用 `py -3.12 -B -X utf8 scripts/check_cpt_release.py --project-deps`。这会在临时副本中运行全套测试与八组 stdio，拒绝放宽离线门禁。`--registered` 另有前提，不是这次隔离验证的一部分。

本机 0.18.0 复测（临时项目及模板副本，原生读取只用合成数据；不需要登录、不写业务库）：

```powershell
py -3.12 -B -X utf8 scripts/check_cpt_release.py --project-deps --steps full structure_stdio cells datasets column_stdio stdio config_stdio delivery_stdio
py -3.12 -B -X utf8 scripts/verify_native_delivery.py
py -3.12 -B -X utf8 scripts/verify_delivery_library.py --semantic
py -3.12 -B -X utf8 scripts/verify_native_structure.py
py -3.12 -B -X utf8 scripts/verify_library.py --structure
```

本机 0.11.0 离线复测（Python 3.12，临时目录，不修改已安装的报表）：

```powershell
py -3.12 -B -X utf8 scripts/check_cpt_release.py --project-deps --steps full cells datasets column_stdio stdio config_stdio
py -3.12 -B -X utf8 scripts/verify_config_library.py
py -3.12 -B -X utf8 scripts/verify_native_config.py
```

以下为 0.9.0 数据列专项离线复测（使用与项目包匹配的 Python 3.12）。第一条在隔离目录依次运行 pytest 和四组 smoke；第二条先复制 CPT 样本到临时目录，再检查条件往返、依赖和旧路径全绑定；第三条用本机 FineReport JAR、JRE 和可用的 javac 检查合成 XML 与内置数据。均不需要预览凭据，也不替代登录后的预览。

```powershell
py -3.12 -B -X utf8 scripts/check_cpt_release.py --project-deps --steps full cells datasets column_stdio stdio
py -3.12 -B -X utf8 scripts/verify_advanced_columns.py --all-bindings
py -3.12 -B -X utf8 scripts/verify_native_columns.py
```

v0.8.0 本机回归通过 131 项 pytest 和 22 组原生片段检查。通过注册入口调用了全部 15 个新增工具，并重放指南中的 16 个 JSON 示例。1,553 份 CPT 中 1,550 份成功修改临时副本并回读，3 份因原有网格问题被拦截。223 份 FVS 回归通过。可点击排序已比对 4 处真实 XML 结构，实际排序和登录后的预览画面尚未验证。

完整命令和限制见[本机验收记录](CELL_TOOLS_GUIDE.md#本机验收记录)与[本机快速使用指南](LOCAL_GUIDE.md)。
