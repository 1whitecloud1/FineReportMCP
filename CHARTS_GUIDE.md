# CPT 原生图表指南（1.0.0）

沿用原表的类型与扩展，不要用相近的类型覆盖未知插件图。先检查 `fr_inspect_chart` 返回的识别结果和资源，再预检；只对明确支持的类型做定点另存。遇到缺失、无法解析的资源，应保留源文件并核对路径。`fr_validate_chart` 的静态结果、`fr_validate_native` 的原生结果和浏览器预览是三个独立结论。此版用真机 Java 读取过十类图表结构，不等于实际页面渲染一致。

适用于 `run_mcp.py` 启动的源码版。处理 CPT 的图表单元格，不改 FVS、FRM 或业务数据库。新图按本机 11.5.16 官方示例的必需结构生成，不复制演示数据、脚本或标识；不是设计器截图复刻。未获授权时 `preview=not_verified`。

## 先定位，再调整

1. `fr_list_chart_types()` 返回 10 个可创建类型及对应官方样本路径。
2. `fr_inspect_chart(viewlet)` 返回各工作表、分块、锚点及图表编号。可用 `sheet`、`block`、`coord` 过滤。区分图表类型、数据定义、样式、坐标轴、交互、资源及未知节点，不运行脚本。检查 `recognition` 和 `editable`，不要把 `partial` 当完整支持。
3. 在空格或空合并区左上角调用 `fr_create_chart`，或对现有图用 `fr_edit_chart`。建议明确传表名；分块 `block`、图表 `index`、组合组件 `component`、轴序号 `axis.index` 均从 0 开始。
4. 写工具均可先传 `dry_run:true`。确认 `changed`、`validation.dependencies` 与 `validation.resources` 后，用同一请求传 `dry_run:false`、`expected_source_sha256`（上一步的 `source_sha256`）。`output_viewlet` 必须是 reportlets 内不存在的新 CPT；省略时分配版本名。下一步输入要用返回的 `output_viewlet`，不要反复从原模板开始。

## 从零创建

以下为 `fr_create_chart` 参数。假设临时模板中已有 `sales`，字段能从内置数据或明确的查询投影验证，且目标空闲：

```json
{
  "viewlet": "测试/销售.cpt", "sheet": "明细", "coord": "A3",
  "chart_type": "column", "title": "各区域销售",
  "data": {"dataset":"sales","category":"area","values":["amount"],"aggregation":"sum"},
  "style": {"legend_visible":true,"colors":["#14766B","#E89F38"]},
  "output_viewlet": "测试/销售_含图表.cpt", "dry_run": true
}
```

- 类型：`column` 柱、`bar` 条、`line` 线、`area` 面积、`pie` 饼、`doughnut` 环、`combo` 柱线组合、`dual_axis` 双轴折线、`gauge` 仪表、`radar` 雷达。组合及双轴各用两个值，顺序为柱/线或左/右轴。
- 数据集：`source:"dataset"` 可省略。单值按系列字段分组时加 `"series":"product"`，多值的系列由各值列决定。汇总支持 `none`（默认）、`sum`、`count`、`average`、`min`、`max`。数据集、分类、系列、值列必须能验证；不执行 SQL 推测字段。
- 单元格：将整个 data 换成 `{"source":"cells","category":"A1","values":["B1"]}`。同网格直接 A1 引用，不接收任意公式、数据集或汇总。空格、引用自身、指向另一张图、合并区内部均拒绝。
- 散点、气泡、甘特、漏斗、词云、热力、树图、地图、钻取地图、3D 及插件等按实际结构只读识别。无法证明的插件与复杂表达式不写回，也不把单元格引用伪装成数据集字段。

## 局部修改

`fr_edit_chart` 支持一次变更多个属性，失败不输出部分结果。下例保留原分类、值列、别名和汇总；切换数据集之前须确认 `sales_new` 的投影：

```json
{
  "viewlet":"测试/销售_含图表.cpt", "sheet":"明细", "coord":"A3",
  "changes":{
    "data":{"dataset":"sales_new"},
    "style":{"title":"调整后销售额"},
    "axis":{"axis":"y","min":0,"max":100000},
    "effect":{"zoom":true,"zoom_type":"xy"},
    "event":{"action":"add","name":"查看明细","target_cell":"B1","parameters":{"区域":"CATEGORY"}}
  },
  "dry_run":true
}
```

五个单项工具直接传对应对象，不包在 `changes` 内：

| 工具 | 参数与约束 |
|---|---|
| `fr_set_chart_data` | `data` 局部重绑。组合图须传 `component`；不切换来源类型、不增减系列、不联动改显示名。 |
| `fr_set_chart_style` | `style` 可含 title、title_color、title_visible、legend_visible、legend_position（原生编号 0–8）、colors（1–64 色）。不覆盖公式或 HTML 标题。 |
| `fr_set_chart_axis` | `axis` 可含 axis（x 或 y）、index、title、min、max、labels、reverse。仅数值轴有范围，且下限小于上限。 |
| `fr_set_chart_effect` | `effect` 可含 tooltip、zoom、zoom_type（x、y 或 xy）、fullscreen、export、toolbar。 |
| `fr_manage_chart_events` | `event` 按名称 add/remove，仅同网格单元格联动，参数来自 CATEGORY、SERIES、VALUE，不注入自定义 JS。 |

`fr_check_dataset_dependencies` 的 `scope=chart` 表示图表字段依赖，未知定义单独报告。资源检查不会联网下载；缺失图片、未能确认的插件、另存后相对路径改指其他资源，均可能触发 C002。C001 表示数据源、类型或编辑范围无法证明；V001 表示静态门禁或请求外差异；P001/P002 分别检查路径和源版本。保留原 `set_chart` 复制接口，使用新功能时优先调用上述 9 个工具。

## 复测

- `py -3.12 -B -X utf8 scripts/check_cpt_release.py --project-deps --steps charts config_stdio`：隔离环境中的回归与实际 MCP 调用。
- `py -3.12 -B -X utf8 scripts/verify_config_library.py`：复制库内样本，对照结构和原件哈希。只在临时副本试改样式。
- `py -3.12 -B -X utf8 scripts/verify_native_config.py`：使用本机 FineReport JAR/JRE 和 javac 读回合成工作簿，不启动平台、不请求预览。详见[兼容矩阵](COMPATIBILITY_1.0.0.md)。

