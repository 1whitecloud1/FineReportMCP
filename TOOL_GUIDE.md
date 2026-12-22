# FineReport MCP 工具选择与参数检查

Codex 和 DSH 若从同一份 `run_mcp.py` 启动，重新连接 `finereport` 后可共用增强功能。可用 `fr_env_status` 查看 `contract.tools`，当前源码版为 179。旧版 EXE 和已运行的旧进程不会自动获得新工具。

网格尺寸请明确写单位，列宽用 `"90px"`，行高用 `"18pt"`，标题用 `"font_size_pt":15`。用 `fr_convert_units` 核实换算，用 `fr_check_pagination` 检查展开宽度，用 `fr_check_crosstab` 检查交叉汇总。允许对照参考成品时再用 `fr_compare_layout`。参见[完整示例](LAYOUT_GUIDE.md)。

## 先核对声明

检查联动报表时，先用 `fr_validate_template` 静态审计，再用 `fr_validate_requirements` 按用户表样核对。适用的 FRDemo 模板可运行 `fr_test_param_scenarios`。最后以 `fr_preview_verify` 的实际 CSV 结果判断在线验收状态。详见[调用示例与结果解释](AUDIT_GUIDE.md)。

工具名不确定时，用 `fr_tool_help` 查询，例如 `{"tool":"去重"}`。传完整名称会返回已注册的 `input_schema`、工具说明及常用示例。可同时传入准备调用的 `arguments`，例如下列参数用来检查一次本地去重请求。

```json
{
  "tool": "fr_db_distinct",
  "arguments": {"table": "STSCORE", "column": "CLASSNO", "limit": 20}
}
```

`valid=true` 表示通过参数形状和常见误用检查。预检不会执行目标工具、写文件、查询数据库或运行完整 SQL 门禁。模板、数据源、权限和业务结果仍需在实际调用时核实。

## AI 编写报表 SQL 的要求

### 帆软原生功能优先

写 SQL 前先确定一行代表什么、哪些字段参与分组、合计应在哪一步计算。SQL 主要负责取数、关联、过滤与必要的业务计算。先按下表判断报表层能否完成需求，再用 `fr_validate_sql_simplicity` 检查拟写的 SQL。

| 需求 | 优先采用的设计 | 对应的普通报表工具 |
|---|---|---|
| 每科成绩、每类销售额各占一列 | 行维度纵向分组，科目或类别横向扩展，交叉格指定左父格、上父格并设置原来的汇总方式 | `fr_set_data_column`、`fr_set_data_group` |
| 编码显示为名称 | 保留实际键，单元格形态使用数据字典 | `fr_set_cell_display` |
| 按区间分档、归并类别 | 自定义分组或公式分组 | `fr_set_data_group` |
| 低毛利标红 | 保留数值，条件属性设置颜色 | `fr_manage_cell_conditions` |
| 按条件统计 | 给数据列加过滤条件，再设置汇总，核对空组和零值 | `fr_set_data_filter`、`fr_set_data_column` |
| 仅在本表计算占比 | 通过父子格、单元格公式引用分子和分母，检查分母为零的情况 | `fr_edit_cpt_grid`、`fr_validate_formula` |
| 仅调整显示次序 | 使用数据列排序或扩展后排序 | `fr_set_data_sort` |

### 保留 CASE 的写法

涉及权限、取数范围、逐行舍入或跨报表统一分组键时，移到展示层可能改变结果。确有必要时，在每个 `CASE` 后紧跟一条业务理由，并在交付时告诉用户该判断负责什么、替换后会影响哪些结果。简单形式 `CASE 字段 WHEN` 和嵌套的每个 `CASE` 都适用。

例如，订单的空地区要在汇总前合并为同一组。只把显示文字换成“未分区”可能留下多个分组。

```sql
SELECT
    o.订单ID,
    CASE /* 保留理由：跨报表共用地区键，空值与空白须在汇总前归为同一组 */
        WHEN o.货主地区 IS NULL OR TRIM(o.货主地区) = '' THEN '未分区'
        ELSE o.货主地区
    END AS 地区
FROM 订单 o
WHERE o.订单ID > 0
```

理由会随查询保存在模板中，请用一句简短的业务说明，避免凭据、参数表达式和敏感数据。S16 会拦截缺失、空白或仅写“业务需要”等占位理由的新查询。理由无法豁免 S14 禁止写死交叉表列的规则。原有模板可先读后审，仅修改控件、样式时无需给历史 SQL 补注释。

### SQL 换行与字段选择

在回复和数据集里都要把 SQL 写成方便阅读的多行查询。主要子句各起一行，每个 JOIN 单独成行，ON 和后续筛选条件缩进四个空格。短字段可以并列，字段达到四个或列表较长时每行一个。CASE 的 WHEN、ELSE 分层对齐。帆软参数表达式保持完整，每个可选筛选条件单独占一行。

```sql
SELECT
    d.订单ID,
    d.产品ID,
    p.产品名称,
    d.数量
FROM 订单明细 d
JOIN 产品 p
    ON d.产品ID = p.产品ID
WHERE d.订单ID > 0
    AND d.数量 > 0
    ${if(len(cat_id)==0,"","AND p.类别ID = "+cat_id)}
ORDER BY d.订单ID, d.产品ID
```

在 JSON 字符串中用 `\n` 表示换行。MCP 写入新建或明确改写的 CPT、FRM 和 FVS 数据集时，会自动给常规 SELECT 和 WITH 查询换行。字符串、带引号的标识符、注释和参数表达式内部保持原样。无法可靠识别的特殊语法保留原文。读取、复制模板及只改控件或样式时保留已有 SQL。`fr_validate_sql_simplicity` 和 `fr_validate_template` 的 S15 是可读性提示，不阻断保存。

优先复用已有查询，只取必要字段。交叉表使用帆软的横纵扩展、父子格、分组和汇总。以成绩表为例，取出 `CLASSNO, STUDENTNO, NAME, COURSE, GRADE`，让 `COURSE` 横向扩展，新增课程无需修改 SQL。班级和学号用字典联动，按控件返回类型安全处理空值和多选。保留业务计算、权限过滤和参数绑定，禁止直接拼接自由文本。

`fr_tool_help` 预检和 MCP 写入请求都会检查本次提交的数据集 SQL。发现按同一维度和指标重复三次及以上的固定列条件聚合，或用嵌套 `CAST` 配合字符串查找做参数匹配时，会指出参数位置并提示简化。请按提示改写后重试。已有查询的读取、只读试跑及未改 SQL 的模板编辑不受此检查影响。

## 常用工具

| 想做什么 | 调用哪个工具 | 参数示例 |
|---|---|---|
| 找到模板相对路径 | `fr_search_templates` | `{"query":"应收应付","ext":"cpt"}` |
| 看模板摘要 | `fr_inspect_template` | `{"viewlet":"GettingStarted.cpt"}` |
| 看普通报表网格 | `fr_inspect_grid` | `{"viewlet":"GettingStarted.cpt","row_end":10}` |
| 看可视化看板 | `fr_inspect_fvs` | `{"viewlet":"demo/example.fvs"}`，路径以搜索结果为准 |
| 查看本地表 | `fr_db_probe` | `{"action":"tables"}` |
| 查本地字段名、类型 | `fr_schema_columns` | `{"table":"STSCORE"}` |
| 查询去重后的班级 | `fr_db_distinct` | `{"table":"STSCORE","column":"CLASSNO"}` |
| 查已配置的外部只读库 | `fr_schema_columns` | `{"source":"oracle","owner":"FRDEMO","table":"STSCORE"}` |
| 查 DBX 的 db19c | DBX 服务的 `schema_columns` | `{"source":"db19c","owner":"FRDEMO","table":"STSCORE"}` |

## 数据来源

- 本地模式读 `FR_DEMO_DB` 或本机 FRDemo 的快照。去重会排除 SQL NULL 并排序，默认返回 20 项，最多 50 项。`truncated=true` 表示仍有更多值。
- `fr_db_probe` 的 `action` 仅有 `tables`、`columns`、`indexes`、`relations` 和 `profile`。不接收 `type`。查列时传 `table` 可限定到单表。
- 外部方言 `oracle`、`mysql`、`postgresql`、`sqlserver` 使用 `FR_READONLY_DSN`。查列按 owner 和表名限定，保留标识符大小写，最多返回 200 列。`mode=degraded_sql` 只提供参考 SQL，不能据此声称已经读到表结构。
- `db19c`、`oracle2`、`dameng` 是 DBX 来源。如果误传给 FineReport 的 `fr_schema_columns`，会返回 `ok=false`、`next_tool` 和 `arguments`，请由客户端调用 `mcp__dbx__schema_columns`。DBX 不可用时报告未验证，不以同名本地表替代。不要在工具参数中传密码或 DSN。
- DSH 若出现 `SetNamedSecurityInfoW` 或 `grantWrite`，请分开检查宿主工作目录和沙箱权限。用模板工具时传 `reportlets` 下的相对路径，无需通过终端访问临时目录。

## 构建 CPT

以下是 `fr_build_cpt` 的调用参数。先交给 `fr_tool_help` 的 `arguments` 检查。输出路径必须尚未存在。

```json
{
  "output_viewlet": "exercises/班级示例.cpt",
  "spec": {
    "datasets": [
      {
        "name": "ds1",
        "kind": "sql",
        "database_name": "FRDemo",
        "params": ["banji"],
        "sql": "SELECT CLASSNO, NAME FROM STSCORE WHERE CLASSNO='${banji}'"
      }
    ],
    "cells": [
      {"coord": "A1", "text": "班级", "style": {"bold": true, "border_color": "#7F9DB9"}},
      {"coord": "A2", "ds_col": "ds1.CLASSNO", "mode": "group", "expand": "vertical"},
      {"coord": "B2", "dataset": "ds1", "column": "NAME", "mode": "list", "left_parent": "A2"}
    ]
  }
}
```

- 参数可写成 `["banji","xuehao"]`，也可写成 `[{"name":"banji","default":"Class1"}]`。仅声明 SQL 参数时默认生成文本控件。下拉联动需要在 `spec.param_panel.rows` 配置控件、字典和上级筛选关系，详见[参数联动示例](PARAM_FIX_GUIDE.md)。
- 数据列使用 `ds_col` 或成对的 `dataset` 和 `column`，同一格只用一种写法。单格内容从文字、公式、数据列中选一项。`mode` 控制列表、分组或汇总，`expand` 独立控制方向。
- 新建时可以传 `style.borders`，如 `{"bottom":{"style":1,"color":"#7F9DB9"}}`。编辑已有格的单边边框用 `fr_set_cell_style`。
- 出现 `V001` 时按消息里的路径修正，例如 `spec.datasets[0].params[1]` 表示首个数据集的第二个参数。切勿盲目删除 SQL 或改换数据库。成功后用 `fr_validate_template`、`fr_inspect_grid` 和 `fr_inspect_param_panel` 复核。静态校验不能证明实时渲染成功。
