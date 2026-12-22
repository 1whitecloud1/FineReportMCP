# 生产报表验收和页面配置

本机源码版有 179 个工具、5 个资源。DSH 使用本项目的 `run_mcp.py` 时，重连 FineReport MCP 并用 `fr_tool_help` 核对工具名和参数。旧 EXE 需要另行升级。模板路径一律相对 reportlets。

## 验收顺序

1. 用 `fr_inspect_template` 核对 SQL、参数、字典和字段，用 `fr_validate_template` 查看静态风险。新增或修改 SQL 前可给 `fr_check_param_expressions` 传 `sql`，已有模板传 `viewlet`。两者选一。
2. 先检查字典和筛选，再核对金额和业务键。`fr_test_param_scenarios` 验证上下级选择和切换。`T09` 表示同名选项，需要用 `fr_check_dictionary_quality` 定位。请分别查看 `passed`、`param_expressions` 和 `preview`。即使金额或筛选试算通过，嵌套表达式仍可能不兼容。
3. 再用 `fr_check_pagination` 核对展开后纸面与 Web 分页。最后在 FineReport 中检查实际界面、打印、导出与联动。填报工具只编辑和检查模板配置，不运行提交事件。

### 参数与字典

`fr_check_param_expressions` 检查同名空值判断、占位符闭合、条件间空格、多选控件返回格式和 IN 引号。`PX01` 表示可选 IN 字符串中又嵌了参数。快照仅对同名的简单数字列表模拟绑定，写入时请改为明确的同名表达式。其他未支持公式会返回未验证。下面的示例仅适用于受字典限制的数字键，禁止直接拼接自由文本。

```sql
WHERE d.订单ID > 0
${if(len(cat_id)==0,"","AND p.类别ID = "+cat_id)}
${if(len(sku_ids)==0,"","AND d.产品ID IN ("+sku_ids+")")}
```

`fr_check_dictionary_quality` 可检查全部面板数据集字典，或指定一个控件与上级值。

```json
{"viewlet":"PROD01/DS/B.cpt","widget":"sku_ids","params":{"cat_id":6}}
```

结果分列统计空键、空显示值、重复键、一键多名、同名异键。显示列可组合编号和名称，保留原始产品 ID 作为实际值。空选不返回任何选项时，传入上级键重新检查。空结果不能作为验证通过的证据。

### 金额与跨表对账

`fr_audit_precision` 默认按工单 A 的十进制四舍五入口径计算。单价和折扣先按 `input_scale` 规整，单价乘数量乘以一减折扣，再按 `scale` 舍入。两种精度默认均为 2，范围为 0 至 8 位。`actual_total` 是快照查询值之和，`expected_total` 是逐行舍入后的合计，`round_after_sum` 是先求和后舍入的对照值。`PR03` 提醒检查微量常数修正。

```json
{"viewlet":"PROD01/DS/A_final.cpt","keys":["订单ID","产品ID"]}
```

检查销售成本时可省略折扣计算。

```json
{"viewlet":"PROD01/DS/A_final.cpt","price_column":"进价","discount_column":null,"amount_column":"行销售成本"}
```

B 未投影必要的源列时，可以明确使用简单表别名补取。`added_fields` 记录了临时添加的列，原模板保持不变。带去重、聚合、复合、窗口或子查询的 SQL 应直接使用结果字段。

```json
{"viewlet":"PROD01/DS/B.cpt","keys":["d.订单ID","产品ID"],"price_column":"d.单价","quantity_column":"d.数量","discount_column":"d.折扣"}
```

`fr_reconcile_reports` 在同一个只读事务里对齐两份模板的明细。默认数据集为 `detail`，金额列为 `行净销售额`。支持 `reference_dataset`、`reference_column` 和按位置匹配的 `reference_keys`。

```json
{
  "viewlet":"PROD01/DS/B.cpt",
  "reference_viewlet":"PROD01/DS/A_final.cpt",
  "keys":["d.订单ID","产品ID"],
  "reference_keys":["订单ID","产品ID"],
  "params":{"cat_id":6,"sku_ids":[29,55]}
}
```

去掉 `params` 检查空选。`delta` 取当前减参考，`absolute_delta` 累计每个键的差额绝对值。`source_only` 和 `reference_only` 分别表示单侧独有键数。重复键默认阻止通过，只有明确要求按组汇总时使用 `aggregate=true`。金额先逐笔舍入到指定精度，超精度原值应同时用精度审计核查。对账比较数据集，报表公式、交叉点合计和导出结果还需单独验收。

三项数据检查仅允许明确使用本机 FRDemo 的 SQL 数据集。参数值采用占位符绑定，未指定的参数按空选处理。不会代入控件默认值或执行 JS。每次查询最多 5,000 行、128 列，差异样本默认 10 个，`limit` 允许 1 至 50。超限、外部库、空结果、不可解释的条件或字段不明时，按提示修复并重试。不要将未验证计为通过。

## 分页与填报

以下两个工具仅传 `viewlet` 时读配置。传修改参数时默认 `dry_run=true`，检查 `validation.settings` 和 `warnings` 后，再带上返回的 `source_sha256` 作为 `expected_source_sha256`，指定新 `output_viewlet` 并设 `dry_run=false`。不覆盖已有文件。

### 分页

`fr_set_production_pagination` 将网页行数应用于整个工作簿，将打印配置应用于指定的普通工作表。`fixed_rows` 可设 1 至 500，传 0 关闭。`page_order` 使用本机原生值 0 或 1。

```json
{"viewlet":"detail.cpt","fixed_rows":10,"first_page_number":1,"page_order":0,"horizontal_center":true,"header_mm":8,"footer_mm":8}
```

- 用 `fr_manage_pagination` 指定重复区，用 `fr_set_cell_properties` 的 `multiple` 设置补齐倍数。行前后分页用 `page_before`、`page_after`，列前后分页用 `page_before_column`、`page_after_column`。
- `fr_check_pagination` 的 `row_counts` 和 `column_counts` 填补齐前展开数。重复表头外，23 条记录按 10 的倍数补 7 行。纸面估算看 `estimated_pages`，网页估算看 `web_pagination`。网页先按可见非重复行分段，再按纸张容量和强制分页细分。自动行高、列分组、跨页合并、条件分页和嵌套分组需要实测。参见[帆软固定行数分页](https://help.fanruan.com/finereport/doc-view-332.html)。

### 填报

`fr_set_writeback_page` 支持整本工作簿的编辑行背景色、自动暂存、离开提示、控件显示和工具栏按钮。行按钮只写入同一行的空白位置。`target` 必须为纵向扩展格。

```json
{
  "viewlet":"write.cpt",
  "auto_stash":true,"unload_check":true,"show_widgets":true,
  "row_color":"#E5F1FF",
  "toolbar":{"append":true,"delete":true},
  "row_buttons":[
    {"coord":"G2","target":"A2","action":"append"},
    {"coord":"H2","target":"A2","action":"delete"}
  ]
}
```

提交映射仍用 `fr_set_writeback`。用 `fr_inspect_writeback`、`fr_validate_writeback` 查看提交器、字段、校验、显式按钮快捷键冲突和行按钮目标。光标移动快捷键和平台权限需要单独确认。新增模板级配置时请检查继承的工具栏，暂存和离开提示以实际填报预览为准。参见[帆软填报页面设置](https://help.fanruan.com/finereport/doc-view-3588.html)。
