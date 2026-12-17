# FineReport MCP 0.9.0 · CPT 数据列高级属性

以下为 0.9.0 引入的列级操作和示例。当前版本的验证边界见[兼容矩阵](COMPATIBILITY_1.0.0.md)。

## 一、入口与兼容性

原版本 0.8.2 的 49 个 MCP 工具和 2 个资源保留，新版本共有 **56 个工具、2 个只读资源**。用项目的 `run_mcp.py` 重新启动 stdio 客户端后查看握手版本。旧 EXE 或运行中的进程不会自动更新。

以下所有路径均相对 `FR_REPORTLETS_DIR`。`coord` 是 A1 地址，定位到合并格左上角；`sheet` 省略时取第一张，`block` 从 0 开始。只操作 CPT。写入工具只进入**新文件**，省略 `output_viewlet` 自动选择版本名。不会自动执行 SQL、填报、真实预览或上传。

| 工具 | 新增能力 |
|---|---|
| `fr_inspect_data_column` | 读取绑定、模式、汇总、父格/继承、过滤树、分组、两种排序、结果筛选/公式、依赖、未知扩展与源哈希。 |
| `fr_set_data_column` | 只接收要改的 `spec` 字段。空白格须同时给出 `dataset`、`column`；不替换普通文本或公式。 |
| `fr_set_data_filter` | 按 `conditions`、`logic` 替换过滤，不是条件样式。`[]` 清空。 |
| `fr_set_data_group` | 用 `group` 指定列表、分组、汇总、公式或自定义组；仅显式请求才可替换自定义组。 |
| `fr_set_data_sort` | `stage=data` 是数据列排序，`stage=expanded` 是扩展后排序；二者独立。 |
| `fr_set_result_filter` | `result_filter` 改 `SelectCount`，不改结果值公式 `Result`，也不是数据列过滤。 |
| `fr_manage_data_column_batch` | 1–256 项同源修改；先形成影响清单，可只预检，最终一次原子另存。 |

`fr_check_dataset_dependencies` 保留原 `references` 及总数，增加 `column_dependencies`、`other_dependencies`、`unresolved_dependencies` 和 `affected_columns`。可按 `dataset_name` 和 `column` 缩小影响清单。原引用列表仍截取前 100 条；新增的列级依赖不截断，带工作表、分块、单元格、角色及字段。父格引用可追到其绑定，关联列按目标数据集计算。动态拼接及外部文件无法静态穷举，未解析项不是零依赖。

## 二、使用示例

假设测试模板 `练习/销售.cpt` 中 `明细` 表有数据集 `ds`，含 `地区`、`销售额`、`日期`，A3 是地区列、B3 是金额列。先根据本地模板修改示例。以下是传入对应 MCP 工具的参数，不是需要粘贴的 XML。

**1. 检查和影响分析。** 分别交给 `fr_inspect_data_column` 和 `fr_check_dataset_dependencies`。

```json
{"viewlet":"练习/销售.cpt","sheet":"明细","coord":"B3"}
```

```json
{"viewlet":"练习/销售.cpt","dataset_name":"ds","column":"地区"}
```

**2. 先预检后另存。** 以下交给 `fr_manage_data_column_batch`，只查看 `impact`、`warnings` 和 `validation`。一项失败则不落盘。如果 B3 已是汇总列且只改函数，直接给 `{"aggregation":"average"}` 即可，不要连带提交未修改的字段。

```json
{
  "viewlet": "练习/销售.cpt",
  "sheet": "明细",
  "dry_run": true,
  "operations": [
    {
      "coord": "B3",
      "changes": {
        "dataset": "ds",
        "column": "销售额",
        "conditions": [{"column": "地区", "operator": "=", "value": "华东"}],
        "logic": "and",
        "mode": "summary",
        "aggregation": "sum"
      }
    },
    {
      "coord": "A3",
      "changes": {"result_filter": {"kind": "top", "count": 5}}
    }
  ]
}
```

复核无误后，用原操作列表，把 `dry_run` 改成 `false`，另加 `expected_source_sha256`，值取预检返回的 `source_sha256`。即使不传哈希，也会在写入前重读并比较源文件。多次单项调用时，每次用上一步的 `output_viewlet` 作为下一步的 `viewlet`，不要用旧源覆盖前一步效果。

**3. 属性约定。**

- `mode` 为 `list/group/summary`。`aggregation` 仅用于汇总，支持 `sum/count/average/min/max`。原有汇总未改函数便沿用；第一次进入汇总而无可继承函数时默认求和并提示。`expand` 独立取 `none/vertical/horizontal`；`left_parent`、`top_parent` 可取地址、`none`（取消）或 `default`（恢复自动）。读取时对应 `parents.left/up` 和继承标记。
- 一个普通条件包含 `column`、`operator` 及一种右值：`value`、`parameter`、`parent`、`related` 或 `value_formula`。例如 `{"column":"地区","operator":"=","parameter":"area"}` 需要已声明参数；`{"column":"地区","operator":"=","parent":"A3"}` 需要已有 A3；`{"column":"地区","operator":"=","related":{"dataset":"地区表","column":"名称"}}` 要能证明关联列存在。比较、前后缀、包含、集合与判空使用本地比较枚举，`is_null/not_null` 不带右值。
- 公式条件示例 `{"formula":"LEN(地区)>0"}`；组合条件可嵌套 `{"conditions":[...],"logic":"or"}`。保留 `JoinCondition` 每条边的连接方式，混合连接的读取结果中包含 `joins`。每棵条件树最多 12 层、256 个节点。公式只接受受限标记、已识别的纯函数和可解析引用，**不执行表达式**，也不允许任意 XML 或 SQL。无法证明的引用拒绝写入。
- `group` 可用 `{"mode":"formula","formula":"ROUND($$$,0)"}`，或 `{"mode":"custom","groups":[{"display":"东部","conditions":[{"column":"地区","operator":"=","value":"华东"}]}],"other":"together","other_display":"其他"}`。其余组处理方式 `keep/discard/together`。`group` 与顶层 `mode/aggregation` 不混用。
- `fr_set_data_sort` 的数据排序传 `rules:[{"column":"日期","order":"desc"}]`，支持多字段，也可单传一条 `{"formula":"销售额","order":"asc"}` 旧式规则。扩展后排序传 `stage:"expanded"`、`rules:[{"coord":"A3","order":"asc"}]`，可配 `header:"A2"` 与 `clickable:true`。空规则且不配表头时清空对应阶段。批量 `changes` 对应 `sort:{"rules":[...]}` 或 `expanded_sort:{"rules":[...]}`。只核验配置，实际执行见兼容矩阵。
- 结果筛选 `{"kind":"top","count":3}`、`{"kind":"bottom","count":3}`、`{"kind":"odd"}`、`{"kind":"even"}`、`{"kind":"serial","indices":[1,3]}`（从 1 起）或 `{"kind":"all"}`（取消）。`result_formula` 单独控制结果公式。
- `raw_extensions` 仅给出路径、指纹和只读标记，不作为写入参数。与修改无关的未知结构原位保留；替换未识别组件或无法安全重绑时拒绝猜测。源含不透明结构时检查可能为 `partial`。列级工具的通过状态指静态结果，`validation.preview` 与涉及排序时的 `validation.sort_runtime` 单独标为 `not_verified`。
