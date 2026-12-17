# FineReport MCP 1.0.0 数据集使用指南

## 文件只读探查与内置快照

先用 `fr_probe_file_dataset(file_path, options)` 查看字段、类型、行数、格式、哈希和工作表，不返回业务行。相对路径以模板目录为基准；绝对路径必须位于模板目录或 `FR_EXCEL_DIR`。不读取远程或共享盘 URL。

- CSV 默认 UTF-8（允许 BOM）和逗号，TXT 默认制表符。`options` 可含 `encoding`、`delimiter`、`header`、`types`，例如 `{"encoding":"gb18030","delimiter":";","types":{"数量":"int"}}`。文本默认保留字符串，以免把 `001` 变成 `1`。CSV 插件能力未验证。
- XML 使用相对于根元素的 `row_path`（默认 `row`），例如 `items/item`。行内只能有字段名唯一、集合一致的简单子元素；不接受 DTD、任意 XPath 或嵌套对象。
- XLS/XLSX 指定 `{"sheet":"预算明细","header":true}`。只读取已缓存的值，不运行公式。按名称选择非首表仅用于快照；原生链接仍限制为首表。空表头、重复表头、无此表、无法无损回读的内容均拒绝。

再以 `fr_import_file_dataset(viewlet, dataset_name, file_path, options, dry_run=true)` 预检，复核目录、快照字段及模板变更。明确另存时传 `dry_run=false`、新 `output_viewlet`、`expected_source_sha256` 和 `expected_file_sha256`。模板和输入文件的哈希分别来自预检。本操作仅向 CPT 或 FVS 新增内置快照，不更新原文件、现有同名数据集或线上数据。结果含有导入的数据，按业务敏感程度保存副本。

## 既有数据集接口

> 本页保留 v0.7.0 发布时的验收记录。v0.8.0 继续提供这 14 个工具，数据集改名已覆盖新增字典和可识别的公式引用。[v0.8.0 使用指南与复测记录](CELL_TOOLS_GUIDE.md) 保留历史示例和验证范围。

在已连接 `finereport` 的会话中，可以直接说出模板名和要做的操作。先试一条只读请求。

> 列出 `MCP示例/地区销量汇总.cpt` 的数据集。查看 `ds` 的字段和参数，预览 5 行，再告诉我哪些单元格用了它。不要打开设计器。

编辑时，服务先在内存中修改并校验，成功后另存新文件。原文件保持不变。**连续编辑时，用上一步返回的 `output_viewlet` 作为下一步的 `viewlet`。** 最后用 `fr_validate_template` 检查输出，按需在已授权的 FineReport 环境中核对渲染。

## 设计器菜单对照

| 设计器菜单 | MCP 入口 | v0.7.0 的范围 |
|---|---|---|
| 数据库查询 | `fr_create_dataset`，`kind="sql"` | 命名连接、SQL、参数、只读试算。默认使用 FRDemo 本机快照 |
| 程序 | `kind="program"` | 配置已部署的 Java 类名和参数。MCP 不加载或执行它 |
| 内置数据集 | `kind="embedded"`、`fr_edit_embedded_data` | 原生内置表的列定义、导入、行列与单元格编辑 |
| 文件数据集 | `fr_import_excel`、`kind="excel"` | `.xls`、`.xlsx` 导入快照或链接首表，未接入其他文件格式 |
| 存储过程 | `kind="procedure"` | 配置命名连接、CALL 和输入输出参数。MCP 不调用过程 |
| 关联数据集 | `fr_create_relation_dataset` | 原生条件合并、FRDemo 查询连接、内置表或 Excel 的按键快照 |
| 树数据集 | `fr_create_tree_dataset` | 按 ID 和父 ID 创建原生递归树。预览返回源记录和父子键 |
| 示例数据集 | `kind="example"` | 从本机 FRDemo 表提取内置样本，默认 `销量` 表 50 行，最多 1,000 行 |
| 服务器数据集 | `fr_list_server_datasets` | 读取本机 FineDB 的 `db.script` 快照，仅列名称和类型。无在线增删改 |

## 14 个工具和参数

`viewlet` 使用 `reportlets` 内已有 CPT、FRM 或 FVS 的相对路径。所有写入工具都可传 `output_viewlet`，省略时自动生成下一版本。输出与目标模板同类型，文件已存在时拒绝覆盖。下表用 `?` 标出可选参数，调用时不用输入问号。

| 操作 | 工具 | 参数（另存路径见上文） |
|---|---|---|
| 列表 | `fr_list_datasets` | `viewlet` |
| 详情与引用 | `fr_inspect_dataset` | `viewlet, dataset_name, probe_columns=false` |
| 新建 | `fr_create_dataset` | `viewlet, dataset_name, kind, spec` |
| 按原类型修改 | `fr_update_dataset` | `viewlet, dataset_name, changes`，使用与 `spec` 相同的键 |
| 删除 | `fr_delete_dataset` | `viewlet, dataset_name`，存在引用或扫描不完整时返回 `blocked_by_dependencies` |
| 重命名 | `fr_rename_dataset` | `viewlet, dataset_name, new_name` |
| 复制到目标模板新版 | `fr_copy_dataset` | `source_viewlet, target_viewlet, dataset_name, new_name?, include_dependencies=true` |
| 数据预览 | `fr_preview_dataset` | `viewlet, dataset_name, params?, limit=20, dialect="sqlite"`，最多 50 行 |
| 编辑内置表 | `fr_edit_embedded_data` | `viewlet, dataset_name, operations` |
| Excel 导入或链接 | `fr_import_excel` | `viewlet, dataset_name, file_path, mode="embedded", sheet?, header=true` |
| 关联 | `fr_create_relation_dataset` | `viewlet, dataset_name, sources, conditions?, join_type="union", left_key?, right_key?` |
| 递归树 | `fr_create_tree_dataset` | `viewlet, dataset_name, source, id_field, parent_field, source_columns?` |
| 服务器目录 | `fr_list_server_datasets` | `query=""` 按名称过滤。快照不可用时返回 `available=false` |
| 检查依赖 | `fr_check_dataset_dependencies` | `viewlet, dataset_name?`，省略数据集名时检查全模板 |

### 用内置表创建一棵部门树

先调用 `fr_create_dataset`。示例明确指定了输出名，重复运行前请换一个新名字或省略输出名。

```json
{
  "viewlet": "MCP示例/地区销量汇总.cpt",
  "dataset_name": "部门",
  "kind": "embedded",
  "spec": {
    "columns": ["部门ID", "上级ID", "名称", {"name":"人数", "type":"int"}],
    "rows": [["01", null, "总部", 50], ["02", "01", "研发部", 20]]
  },
  "output_viewlet": "我的报表/部门表.cpt"
}
```

再调用 `fr_create_tree_dataset`。无法离线取列的来源可用 `source_columns` 按查询顺序提供全部列名。

```json
{
  "viewlet": "我的报表/部门表.cpt",
  "dataset_name": "组织树",
  "source": "部门",
  "id_field": "部门ID",
  "parent_field": "上级ID"
}
```

在返回的新模板上预览“组织树”。`__node` 和 `__parent` 分别显示节点和上级，树的实际展开由 FineReport 处理。复制树时，默认递归复制源表。同名来源定义不一致时停止。关闭 `include_dependencies` 后，目标模板需已有对应来源。

### 内置表的行列编辑

`fr_edit_embedded_data` 依次处理 `operations`。下方示例把第二行人数改为 23，再追加财务部。

```json
{
  "viewlet": "我的报表/部门表.cpt",
  "dataset_name": "部门",
  "operations": [
    {"op":"set_cell", "row":2, "column":"人数", "value":23},
    {"op":"append_rows", "rows":[["03", "01", "财务部", 8]]}
  ]
}
```

- 行号 `row` 和整数列号 `column` 从 1 开始，表头不计入行号。`column` 也可传唯一列名。
- `insert_row`、`set_row` 使用 `row, values`。`delete_row` 使用 `row`。`append_rows`、`replace_rows` 使用 `rows`。整行可给等宽数组或字段对象，字段对象中漏写的列置空。
- `add_column` 使用 `name, type?, default?`。`delete_column` 使用 `column`。`rename_column` 使用 `column, name`。新字段须非空且不重名。已经引用的数据集禁止直接删列或改名，参与纵向合并的表不能单独加列。
- 旧模板有空列名、重名时，预览返回 `column_map`，列出原名 `name`、预览键 `key` 和列号 `column`。使用整数列号和整行数组可以保留原表头。列名与类型数量不一致时拒绝推测，详情返回 `read_error`。
- 列默认 `string`，常用类型为 `int`、`double`、`decimal`、`boolean`、`date`、`datetime`、`timestamp`。日期写 `2026-12-15`，时间写 `2026-12-15 08:00:00`，精确到秒且不带时区。新列的 `long`、`bigint` 按整数校验后存为 `decimal`，`float` 存为 `double`，避免本机原生读取器将其读作文本。预览以字符串保留十进制精度，编号需保留前导零时用 `string`。
- 原生行格式把空字符串和空值视为同一值。单行单列且仅有空值无法无损保存。文本可含换行和制表符，字面量 `&n;`、`&t;` 为保留序列。每份内置表限 100 万单元格，解压后最多 32 MiB。

### Excel 与关联

> 将 `D:\FineReportMCP\imports\预算.xlsx` 的“年度”工作表导入部门表，命名为“预算”。按部门ID做左连接，保留没有预算的部门，另存并预览结果。

- `mode="embedded"` 保存快照。来源可为模板目录内的相对路径，或 `FR_EXCEL_DIR` 下的绝对路径。本机导入目录默认为 `D:\FineReportMCP\imports`。可指定 `sheet`，默认首表。
- `mode="link"` 建立 Excel 文件数据集。文件必须在 `reportlets` 内，使用首表，省略 `sheet`。`kind="excel"` 也可直接配置 `spec.file_path` 和 `spec.header`。链接文件移动后需调整路径。
- `header=true` 使用首行字段名。无表头可设为 `false`，离线预览生成“列1”等名称。MCP 仅读取已保存的值，不计算公式，缺少缓存的公式可能显示为空。Excel 文件最大 32 MiB，工作表最多 100 万单元格。
- `join_type="union"` 创建原生 `ConditionTableData`，按来源纵向合并。`sources` 至少两个不同名称，字段应一致。`conditions` 逐项对应来源，例如 `["=1=1", null]`，条件表达式需由 FineReport 运行。`fr_create_dataset` 的 `kind="union"` 可单独创建无条件 `UnionTableData`。
- `join_type="left"` 或 `"inner"` 需要两个来源和 `left_key, right_key`。两份 FRDemo 查询生成含原查询副本的新 SQL，原查询定义变化后需重建。两份内置表或 Excel 可混用，结果为静态内置表，来源数据变化后需重新生成。新结果不保留对来源名称的动态引用。

### SQL、程序和存储过程

`fr_create_dataset` 的 `spec` 可使用下面的配置。表名、连接名和 Java 类名需与目标环境一致。

| `kind` | `spec` 示例 |
|---|---|
| `sql` | `{"database_name":"FRDemo","sql":"SELECT 地区, 销量 FROM 销量 WHERE 地区='${area}'","params":[{"name":"area","default":"华东"}]}` |
| `example` | `{"table":"销量","limit":20}` |
| `program` | `{"class_name":"example.DepartmentData","params":["area"]}` |
| `procedure` | `{"database_name":"业务库","sql":"{call demo(?)}","params":[{"name":"area","type":12,"direction":"in"}]}` |

SQL 新建时可自动提取简单参数。修改时增加了参数，需要通过 `changes.params` 提交完整声明。试算用 `params` 对象，例如 `{"area":"华东"}`。只读查询须通过 SQL 检查，显式列字段并加过滤条件。复杂 FineReport 动态表达式需在设计器验证。过程参数使用 JDBC 类型码和 `in`、`out`、`inout` 方向，参数个数应与占位符一致。

`dialect="sqlite"` 在本机 FRDemo 快照试算。外部 SQL 预览支持 `mysql`、`postgresql`、`oracle`、`sqlserver`，需要对应驱动和 `FR_READONLY_DSN`。请确认该只读连接指向预期数据库。外部数据库未纳入本机验收。

### 依赖检查与另存

重命名会同步可识别的单元格、公式、字典、图表、树和关联来源。FVS 还检查页面配置、内联图表和独立资源。`reference_count` 为识别到的位置总数，详情最多展示前 100 处。未发现引用的数据集列在 `unused_candidates`，动态脚本拼接、跨模板调用和插件可能仍会使用它们。预计算大屏应在设计器中复核联动。

## 本机验收记录

2026 年 12 月 15 日，使用本机 FineReport 11.5.16 和项目独立 Python 环境。模板写入测试均使用临时目录或内存副本。

| 检查 | 结果 |
|---|---|
| 自动化测试 | 57 项通过 |
| `scripts/smoke_datasets.py --registered` | 注册入口报告 0.7.0、34 个工具、2 个资源，实际调用 14 个新增工具。本机服务器目录快照有 4 项 |
| `scripts/verify_native.py` | 本机原生 Java 读取器验证内置表、树、条件关联、无条件合并、Excel、存储过程、程序和 SQL 的配置。核对 60 行含中文及转义字符的样本和 11 种输入类型。需要 `javac` 和本机 FineReport JRE |
| `scripts/verify_datasets.py` | 扫描 1,553 个 CPT 和 223 个 FVS，共 2,937 个数据集。1,451 个内置表在内存中回写后，列名、类型与各行值一致。另有 2 个因原始定义不一致被拦截 |
| `scripts/smoke_stdio.py` | 两个本机示例通过结构与 SQL 检查。预览服务要求登录，未验证最终画面或联动 |

`年度财务分析报告.cpt` 中有一个内置表只定义了 1 个列名和 2 个类型。`cloud.fvs` 中有一个内置表定义了 2 个列名但缺少类型。此次保留这两份文件的原始内容。详见[本机快速使用指南](LOCAL_GUIDE.md)中的复测命令。

