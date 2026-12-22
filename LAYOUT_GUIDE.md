# CPT 版面、分页与交叉表验收

使用本机源码入口 `run_mcp.py`，重新连接后通过 `fr_env_status` 确认有 179 个工具、5 个资源。先用 `fr_inspect_grid` 核对单元格与列宽行高。调用前可将示例参数放入 `fr_tool_help` 的 `arguments`。文件名均为 reportlets 内的相对路径，写入请另存。

## 长度和字号

本机 FineReport 11 在 96 dpi 下每像素为 38,100 FU，每磅为 50,800 FU，每毫米为 144,000 FU。行列尺寸可用 `px`、`pt`、`mm`、`cm`、`in`、`fu` 和兼容单位 `ch`。字号按 1/8 磅存储。

| 用途 | 建议参数 | 含义 |
|---|---|---|
| 列宽 | `"90px"` | 90 像素。旧数字 90 是 90 个约定字符宽，每字符 290,000 FU，约合 685 像素 |
| 行高 | `"18pt"` | 24 像素。旧数字 18 是 18 像素 |
| 字号 | `{"font_size_pt":15}` | 等效于 `{"size":"15pt"}` 或 `{"size":120}`，只传一项 |
| 纸幅 | `"paper":"A4"` | 可选 A3、A4、A5、letter、legal。自定义时改用 `paper_width` 和 `paper_height`，如 `"210mm"` 与 `"297mm"` |

`fr_convert_units` 可核对长度或原生字号。传 `{"value":15,"unit":"pt"}` 返回 20 px 与 `font_raw=120`。传 `{"value":90,"unit":"font_raw"}` 得到 11.25 磅。若 `font_exact=false`，换算值不能直接精确写成字号。字号写入拒绝隐式舍入。

## 新建和另存

`fr_build_cpt` 支持如下参数。原生斜线由 `BiasTextPainter` 绘制，labels 按原生顺序传两个或三个非空标题，`backslash` 默认 false。标题内不含竖线或换行。普通斜线可用 `set_cell` 改写或替换成文字。复杂自定义斜线、图表、公式及绑定格请先检查，工具会拒绝直接用斜线覆盖这些对象。

```json
{
  "output_viewlet": "exercises/版面样例.cpt",
  "spec": {
    "cells": [
      {"coord":"A1:D2","text":"销售概况","style":{"bold":true,"font_size_pt":15}},
      {"coord":"A3:B3","diagonal_header":{"labels":["产品","销售员","地区"],"backslash":false}},
      {"coord":"C3","text":"销量"},
      {"coord":"D3","text":"合计"}
    ],
    "col_widths":["90px","90px","90px","100px"],
    "row_heights":{"1":"18pt","2":"18pt","3":"48px"},
    "page":{"paper":"A4","orientation":"landscape","margins_mm":{"left":8,"right":8,"top":8,"bottom":8}}
  }
}
```

`fr_edit_cpt_grid` 的 `operations` 可混合 `set_dimensions`、`set_page_layout`、`set_cell`。行号从 1 开始，列名用字母。数组从第一行或第一列依次设置，对象只修改指定位置。未指定的页边距保留。可用 `freeze`、`repeat_rows`、`repeat_cols` 配置冻结与重复区域。已有模板仅显式 `auto_fit_paper=true` 时自动扩纸。固定纸幅请关闭自动扩纸，避免纸宽掩盖列宽错误。

```json
{
  "viewlet":"exercises/版面样例.cpt",
  "output_viewlet":"exercises/版面调整.cpt",
  "operations":[
    {"op":"set_dimensions","col_widths":{"C":"24mm"},"row_heights":{"3":"42pt"}},
    {"op":"set_page_layout","paper":"A4","orientation":"portrait","repeat_rows":"1:2"},
    {"op":"set_cell","coord":"A3","diagonal_header":{"labels":["产品类型","销售员","地区"]}}
  ]
}
```

## 验收顺序

如果整行或整列连同重复区域只超出纸幅不足一个像素，PG12 会提示核实取整效果并保留未知页数。要求横向一页时，无法确定横向页数也不能通过。

1. `fr_validate_template` 检查静态结构，`pagination` 返回分页问题与各工作表摘要。遇到至少三列且不少于半数列宽超过 480 px 时，PG10 会要求复查单位。单列过宽、行高超过 240 px 或纸张长边超过 420 mm 会提示。真正需要超宽版面的场景可人工复核。
2. 对普通交叉表调用 `fr_check_crosstab`。只读本机 FRDemo，支持单表明细投影、旧样例的星号投影、可选 `WHERE 1=1` 和简单排序。工具按表和字段生成固定分组计数，不执行模板 SQL，不返回业务明细。参数、筛选、连接查询、外部库或无法确认的明细返回 `not_verified`。默认期望求和，多个记录落在同一交叉点却未汇总会触发 X04。交叉点检查的 `passed` 和 `pagination.passed` 分开判断。
3. 调用 `fr_check_pagination`。为每个扩展位置传**展开后的总数**，含原行或原列。例如 C 列最终有两个类型，第四行展开为九名销售员。估算扣除页边距、页眉页脚和重复区域，按完整行列排版。缺数量时 PG05 提醒，`incomplete=true`，`estimated_pages=null`。要求单页宽度时显式传 `require_single_width=true`，超宽或数量不全触发 PG09。
4. 允许看参考成品时用 `fr_compare_layout` 对照本机官方 CPT。默认比较首张普通工作表，可用 `sheet` 与 `reference_sheet` 指定。行高列宽容差默认 10%，`limit` 控制差异明细条数。默认父格与显式父格可能等效，需结合题意复核。闭卷时仅由阅卷人对照。
5. 使用有权限的帆软预览或导出复核数据和打印。静态估算不模拟自动行高、缩放、强制分页、跨页合并和动态公式。缺少实际渲染证据时保留 `preview=not_verified`。DS 练习另见[评分办法](exercises/DS01/阅卷说明.md)。

以下三个请求依次检查交叉点、展开后分页和样例差异。

```json
{"name":"fr_check_crosstab","arguments":{"viewlet":"example.cpt","row_cells":["A4","B4"],"column_cell":"C3","value_cell":"C4","expected_aggregation":"sum"}}
```

```json
{"name":"fr_check_pagination","arguments":{"viewlet":"example.cpt","column_counts":{"C":2},"row_counts":{"4":9},"require_single_width":true}}
```

```json
{"name":"fr_compare_layout","arguments":{"viewlet":"example.cpt","reference_viewlet":"demo/NewbieGuide/交叉报表.cpt","tolerance_pct":10,"limit":40}}
```
