# FineReport MCP 1.0.0：交互、交付与验收

**结果分层**：透明区分静态、原生、在线三个范围。返回中的 `schema_version` 是接口版本。模板实际落盘时 `change_set.published=true` 表示本地副本已经写入，不代表平台发布；交付文件单独列出来源、基线和输出摘要。预览或导出缺少授权时不填充模拟结果。`http_checked` 表示收到了匹配类型的响应，不能证明浏览器画面正确；登录页、异常响应、空文件和格式不符均不能算导出成功。

`D002` 表示候选中出现不在请求范围内的变化；`P002` 表示源或依赖变化。发生冲突应先重新预检而不是覆盖目标。完整平台授权和调度限制见[平台指南](PLATFORM_GUIDE.md)。下文为 0.15 至 0.18 已有能力的延续。

使用入口是 `run_mcp.py`，不是上游旧 EXE。查看[兼容矩阵](COMPATIBILITY_1.0.0.md)。下文文件名均为示例。脚本仅处理合成内容或临时副本。

## 1. 看板：点击地区，筛选明细

1. `fr_inspect_fvs_events(viewlet)` 返回入口、动作、触发字段、目标、表格、刷新、页面轮播和警告；可按 `page` / `widget` 缩小范围。输入 ID 或唯一名称。`references_valid=false` 时先修复原有引用，不能继续另存。
2. `fr_edit_fvs_table` 只给 `viewlet,widget` 时检查。当前例子假定看板上已存在名为“地区图”和“明细”的组件、一个有 `area,amount` 的 `sales` 数据集，明细是两列简单私有 .ec。第一步另存：

```json
{
  "viewlet": "销售.fvs", "widget": "明细",
  "dataset": "sales",
  "columns": [
    {"field": "area", "title": "地区", "width": 120},
    {"field": "amount", "title": "金额", "visible": true}
  ],
  "pagination": true, "style": {"font_size": 12, "bold": true, "color": "#305080"},
  "output_viewlet": "销售_明细.fvs"
}
```

3. `fr_set_fvs_linkage` 中 `mapping` 是“源组件字段 → 目标参数”，可选 `filters` 是“目标表字段 → 目标参数”。下面的配置在一次保存中写入点击动作与明细列等值条件，不是仅增加一个名字相同的参数。

```json
{
  "viewlet": "销售_明细.fvs", "source": "地区图", "target": "明细",
  "mapping": {"area": "region"}, "filters": {"area": "region"},
  "output_viewlet": "销售_联动.fvs", "dry_run": true
}
```

检查返回的 `source_sha256`，写入时原参数不变，传 `dry_run=false` 和 `expected_source_sha256`。不能覆盖目标、未知筛选条件或共享资源。列投影限定为等列数、首行表头和一行明细；不替换复杂表、外部工作簿和合并单元格。列显示通过宽度控制，不能全隐藏；样式克隆后只用于目标表格。`pagination` 是表格按钮，不是页面轮播。

4. `fr_manage_fvs_events` 支持 `inspect/add/delete/reorder/enable`。例如给组件增加 `actions=[{"type":"hide","widget":"提示"},{"type":"jump","page":"详情"}]` 并设 `action="add"`。还可选 `show/link/url/popup`，网站链接仅允许无身份、查询串、片段和占位符的 HTTPS 地址。重排使用 `event_id` 加全部原动作 ID 的 `order`，启停使用 `enabled`。旧格式和未知/脚本/条件动作只读。先查入边再删组件，不强删。
5. `fr_set_fvs_refresh` 设置全局或指定组件的 `enabled,interval_seconds`；`fr_set_fvs_pagination` 是页面的 `autoplay,interval_seconds,loop`。间隔范围 1–86400 秒。
6. `fr_validate_fvs_interactions` 先查双存储、引用、SQL 和脚本。获准后才可显式 `preview=true` 请求 HTML。即便 HTML 可加载，浏览器里点击后只剩对应地区、换地区不残留、轮播和刷新不重置条件等仍须实测，不能由静态检查推断。

## 2. 导出和打印元数据

- 本机配置 `FR_EXPORT_DIR`：已存在、与 reportlets 完全分离的绝对目录。`output_file` 仅给普通文件名，不能含目录，禁止重名。目标文件系统需支持同目录硬链接。
- `FR_BASE_URL` 使用获准的 FineReport 地址，远端仅 HTTPS；仅环回测试可 HTTP。导出不自动调用平台登录，不跟随重定向。若需要，单独在本机安全环境中设置 `FR_EXPORT_TOKEN`，仅通过 Bearer 头发送。`FR_EXPORT_PARAMETERS=region,month` 只放允许出现在查询串的非敏感参数名。不要把口令、连接信息、敏感值放入参数或日志。
- `fr_export_report` 通用入口，例如 `{"viewlet":"销售.cpt","format":"csv","output_file":"sales.csv","params":{"region":"华东"}}`。也可使用 `fr_export_excel`、`fr_export_pdf`、`fr_export_word`、`fr_export_image`。Excel 为 XLSX，Word 为 DOCX，不接受旧版二进制 XLS/DOC。CPT 支持 PNG/JPG，FVS 仅请求合并的单张 PNG；实际按响应而非扩展名验收。
- `fr_batch_export` 提供 `jobs` 数组，每项字段同通用入口（超时在批次顶层，1–60 秒/次，1–10 个文件）。先把整批校验到临时文件，二次核对源、目标和暂存内容，再以排他方式逐个交付。出错只回撤本批拥有的链接；遇到外部并发替换时不得删除他人文件。不是跨进程数据库事务，断电中断请检查目录。
- 响应上限 32 MiB。登录页/未授权 `requires_login=true`，不生成伪报表。XLSX 与 CSV 查表头、非空数据及公式错误；XLSX 逐 Sheet 校验，DOCX 需有效主文档和非空文本。PDF 解析传统 xref 和页树，暂不接受加密、增量或压缩交叉引用表。图片验证实际格式、尺寸、颜色模式和解码，限 2400 万像素单帧。返回绝对路径、大小、摘要、SHA-256，文件可读不代表业务数据正确。
- `fr_set_print_settings`、`fr_set_header_footer`、`fr_set_watermark` 只给模板路径时是只读检查。可选纸张 A3/A4/A5/letter/legal，纵向 `portrait` 或横向 `landscape`，`margins_mm` 含 top/left/bottom/right。页眉、页脚 `header/footer` 用 left/center/right 的纯文本，不替换复合对象、页码公式或图片；水印使用 text/enabled/font_size/color。只修改模板副本，不发打印任务。

官方参考：[普通报表导出](https://help.fanruan.com/finereport-tw/doc-view-4607.html)、[FVS 图片导出](https://help.fanruan.com/finereport/doc-view-5296.html)。目标安装的版本、插件及授权决定实际响应。

## 3. 单次另存与核对

`fr_apply_changeset` 默认只预检，当前只支持同一 CPT 内的 1–32 步。步骤不能指定输入、输出路径，不能脱离批次另存，不能执行平台请求或真实填报。示例以单张普通网格、空闲 B2/C3、无同名控件为前提：

```json
{
  "viewlet": "空表.cpt",
  "output_viewlet": "验收.cpt",
  "steps": [
    {"tool":"fr_create_dataset","args":{"dataset_name":"sales","kind":"embedded","spec":{"columns":["area",{"name":"amount","type":"int"}],"rows":[["East",2],["West",3]]}}},
    {"tool":"fr_edit_cpt_grid","args":{"operations":[{"op":"set_cell","coord":"B2","ds_col":"sales.area"}]}},
    {"tool":"fr_add_param_widget","args":{"name":"city","widget_type":"text"}},
    {"tool":"fr_create_chart","args":{"coord":"C3","chart_type":"column","data":{"dataset":"sales","category":"area","values":["amount"]}}}
  ]
}
```

审核 `changes`（其中 `step_indices` 为从 0 开始的步骤序号）、`diff_counts` 和 `validation`。复用同一目标、源与完整步骤，加入 `dry_run=false`、`expected_source_sha256`、`expected_plan_sha256`，其值分别取预检的 `source_sha256` 和 `plan_sha256`。哈希用于绑定版本和请求，不是身份凭据。最后一步失败时不发布，中间文件只在私有工作目录。`fr_restore_as_copy` 需要历史文件的确定哈希和同目录未使用的新路径；不会自动选择历史版本、覆盖或提交。

| 工具 | 能证明什么 | 不能证明什么 |
|---|---|---|
| `fr_diff_template` | 比较同类型 CPT / FVS；`requested=[{"category":"cell","field":"filter","sheet":"Main","coord":"A1"}]` 标记预期字段。忽略 ZIP 顺序、格式化缩进和识别到的元数据时间戳；保留字面空白，报告绑定、筛选、汇总等变化。 | 未指定即归入未请求变化。仅给审核信息，不自动授权写入。摘要截断时核对 total 和 unrequested_count。 |
| `fr_compare_data` | 对照两组已获得的唯一主键结果。格式为对象行数组，或 `{"source":"sql","columns":["id","amount"],"rows":[[1,3]]}`。用 `primary_key`、`totals`、`group_by` 和可选 `columns` 看缺行、差异列、精确总计及分组总计。 | 不执行 SQL；主键、分组值用摘要定位，不回显整行。检查 `equal`，不能仅看 `ok`。 |
| `fr_test_filters` | 在给定 `baseline,field,primary_key` 下，传入 `cases`。类型 `all/single/null/nonexistent` 分别表示全量、已知单值、字段为 null 和不存在值。各项传 `rows`，单值和不存在值另传 `value`。 | 只检查提供的结果，不能证明线上控件真的发送了请求。 |
| `fr_validate_formula` | 识别已知错误值、空表达式、引号、括号和末尾运算符等。授权后可显式用 CPT CSV 请求复核。 | 不是完整公式求值器。 |
| `fr_validate_chart` | 静态绑定与内置表或调用者提供的 `results={"sales":[{"area":"East","amount":2}]}`。区分空图、缺分类、缺值、未证实来源。 | 不以结构有效替代真实渲染。 |
| `fr_validate_native`、`fr_batch_validate` | 分列 Python 静态、Java 读取、真实预览。批量 1–50 份，逐份给结果。 | Java 和预览均默认关闭。FVS 原生仅解析 FR JSON，不等于整套插件渲染。 |
| `fr_visual_compare` | 仅比较交付目录中两张同尺寸图片，按通道阈值汇总像素差异与边框。 | `data_verified=false`。没有自动登录或自动操纵浏览器。 |

Java 读取仅对本机操作人员逐一批准的模板开放：在受信环境配置 `FR_NATIVE_TRUSTED_SHA256`（英文逗号分隔），再指定 `native=true`。需要本机 `FR_HOME`、FineReport 11 依赖、javac 和仓库 scripts。**不要自动把待检查的不可信文件加入列表。** 未批准或缺组件返回 `not_verified`，不是通过。预览需另有授权，不能因为文件已授权原生读取就视为已获准在线预览。

## 4. 在线只读：没有确认接口即不启用

这里没有“通用默认开放平台 URL”。参考[帆软开放平台插件历史资料](https://help.fanruan.com/finereport/edition-view-56173-52.html)核实目标版本、实例的真实接口清单和授权方式。以下是**本项目的只读适配契约**，不是对目标插件存在某个路由的承诺；若平台不满足，需由平台方提供已审定的只读映射，不能拿测试路由去探测平台。

1. 使用 `FR_ONLINE_MANIFEST` 指向管理员批准的本机绝对路径，`FR_ONLINE_MANIFEST_SHA256` 固定该文件原始字节指纹。文件为 UTF-8 JSON，最多 64 KiB，禁止重复键。独立环境变量 `FR_ONLINE_TOKEN` 仅供当前凭据使用，不在清单、模板或 MCP 请求中放令牌。**每个权限主体使用独立服务进程和环境**，不把共享令牌当作多用户身份隔离。
2. 清单键：`profile="fr-readonly-v1"`、`plugin_version`（已核实版本）、`confirmed_read_only=true`、`auth="bearer"`、`base_url`（HTTPS；环回测试例外）、`operations`、可选 `mask_fields` 数组。`operations` 只列实际批准项，每项只含 `method="GET"` 和经核对的 `path` 相对路径（以 / 开头）。缺清单、指纹不符或未登记操作返回 `unsupported / not_verified`。不给调用者传 URL、任意请求头、登录或管理接口的能力。
3. 操作与入口：

| 清单键 | MCP 工具 | 必须证明的权限 |
|---|---|---|
| templates | `fr_list_online_templates` | directory、template、file |
| template_params | `fr_get_online_template_params` | 同上，使用 `template_id="online:ID"` |
| datasets | `fr_list_online_datasets` | dataset |
| dataset_columns | `fr_get_online_dataset_columns` | dataset，使用 `dataset_id="server:ID"` |
| run_template | `fr_run_online_template` | directory、template、file、fields |
| dataset_data | `fr_get_online_dataset_data` | dataset、fields |
| connections | `fr_check_online_connection` | connection，仅 ID 与名称 |

每次传 `limit=1..200`、`offset=0..100000`，可设 `timeout_sec=1..20`。适配端收到同名分页参数、去前缀的 `id`，数据操作另收 JSON 编码的 `fields`（显式 1–32 列）与可选 `params`（最多 32 个普通键值）。这些值会进入查询串，勿传敏感值。只读接口必须自身执行最小授权、查询时限和数据范围限制；客户端还拒绝超界或缺少授权证据的响应，最大 2 MiB，不跟随重定向。

成功响应为 HTTP 200 application/json，顶层 `permissions` 显式布尔权限、`items` 数组及 `has_more` 布尔。目录列表每条也需 `permissions,id,name`，模板另含 `directory`；参数/字段项仅取 `name,type,allowed=true`，字段结果另含 `dataset_name`。数据结果必须给 `allowed_fields`，只投影请求列并按 `mask_fields` 置为 `***`；凭据列直接拒绝。接口明确返回 `denied` 时区分目录、模板、文件、数据集、连接、字段；其余 403 不推测具体权限。超时、需要登录、服务异常和内容不符分别报告，不读取本地数据库代替在线结果。

资源 `finereport://online/templates`、`finereport://online/connections`、`finereport://online/datasets` 只读首屏。绑定图表或参数字典时分别传 `{"server_dataset":"server:sales","category":"area","values":["amount"]}`、`{"server_dataset":"server:sales","key":"area","value":"area"}` 代替本地 `dataset`。服务查询字段后只写名称引用到新副本，不拷贝在线行；字段无权、字段列表不完整、存在同名本地数据集或试图混用两种来源，均拒绝保存。实际平台绑定、不同账号可见范围、在线数据和浏览器交互仍需在获准的隔离环境复核。
