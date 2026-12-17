# CPT 填报配置指南（1.0.0）

从 1.0 开始，模板另存还会返回 `change_set`。成功只代表新文件已生成，和真实提交、线上授权无关。预检之后如模板或依赖已变，返回 `P002` 时重新检查字段、提交顺序与键，不要复用旧结论。原生 Java 测试只读入四种配置，不执行提交。

**只配置，绝不提交。** 本版支持在临时模板中生成、检查和另存 `ReportWriteAttr`。没有真实提交工具；不改变数据库表、主键或唯一约束。未核对线上数据库元数据，`database=not_verified`。要确认预览，请另行使用获授权的隔离环境，勿在业务库试填。

## 从读取到另存

1. 用 `fr_inspect_writeback(viewlet)` 读取每个工作表的 `configured`、提交器顺序、连接、表、字段、控件/数据列、键、校验器及事件。可加 `sheet` 定位单表。按钮与监听器是全工作簿摘要。
2. 以已确认的表结构准备离线 `catalog`，不含密码、连接串或业务行。每张表含 `connection`、`table`、`columns`，另有 `primary_key` 和/或 `unique_keys`（数组的数组）。若使用 schema，两边必须一致。字段、表名和 schema 只限非数字开头的字母、汉字、数字或下划线，连接名是本地别名。
3. `fr_validate_writeback(viewlet,catalog,relations)` 返回 `sheets[].issues` 与 `writeback_gates`，另有全局 `issues`、`warnings`。只读检查可省略 catalog，但未核对数据库元数据并不表示表或字段实际存在。`fr_validate_template` 中的 `writeback` 同时报告填报问题；静态错误影响整体验证。
4. 每个写工具均接受 `dry_run:true`、可选 `output_viewlet` 与 `expected_source_sha256`。先核对变更和静态检查，再以返回的 `source_sha256` 作为 `expected_source_sha256`、同一请求改 `dry_run:false`。若目标已存在或源已变化，不产生新文件。后续操作以返回的 `output_viewlet` 作为输入。

## 示例：两张表一起预检

为有 `data`、`detail` 两个工作表的临时模板调用 `fr_set_writeback`。两张表都必须有真实 B1，`data` 还需 A1。示例仅说明配置结构，不能替代实际表清单。

```json
{
  "viewlet":"测试/主明细.cpt",
  "catalog":[
    {"connection":"Demo","table":"orders","columns":["id","area"],"primary_key":["id"]},
    {"connection":"Demo","table":"lines","columns":["id","item"],"primary_key":["id","item"]}
  ],
  "sheets":[
    {"sheet":"data","submitters":[
      {"name":"save","connection":"Demo","table":"orders","mode":"insert","keys":["id"],
       "fields":[{"column":"id","cell":"B1"},{"column":"area","cell":"A1"}]}
    ],"validators":[{"name":"positive","cell":"B1","operator":">","value":0,"message":"编号应为正数"}]},
    {"sheet":"detail","submitters":[
      {"name":"save","connection":"Demo","table":"lines","mode":"insert","keys":["id","item"],
       "fields":[{"column":"id","master_cell":{"sheet":"data","cell":"B1"}},{"column":"item","cell":"B1"}]}
    ]}
  ],
  "relations":[
    {"master":{"sheet":"data","submitter":"save","column":"id"},
     "detail":{"sheet":"detail","submitter":"save","column":"id"}}
  ],
  "output_viewlet":"测试/主明细_复核.cpt",
  "dry_run":true
}
```

- 同一表按提交器名称合并。新增须显式给出连接、表、类型、键和全部映射。已有提交器只更新请求中的属性，省略不等于删除。每张表可传 `order:["先执行","后执行"]`，须覆盖所有提交器，不能重复。没有改变工作表显示顺序，也不承诺不同表的真实提交事务或执行效果。
- 键为原生 `ColumnConfig.isKey` 的匹配列，必须恰好匹配清单中的一组完整键。本工具采取比原始样本更保守的策略：即使 insert 也需要明确的键；update 和 intelligent 另须至少一个非键列。
- 映射每项含 `column` 及下列来源之一：`cell:"A1"`、`cells:["A1","B1"]`、`parameter:"city"`、`master_cell:{"sheet":"data","cell":"B1"}`。可选 `template_field` 核对实际控件名或数据列名，`skip_unmodified` 只接受布尔值。参数须唯一声明。
- 主从表关系必须真实引用另一张表同连接的键单元格，或在关系声明中明确绑定相同参数；不靠名称推断。跨表引用用原生公式，例如 `=data!B1`。不得成环。任一表、提交器、子事件或关系出错，整批无输出。

## 单项工具

操作前先确认实际名称。以下工具都需 `viewlet`、`sheet`、`catalog`；除校验器外还需 `submitter`。

| 工具 | 其余参数（示例） |
|---|---|
| `fr_manage_writeback_fields` | `changes:[{"action":"add","column":"amount","cell":"C1"}]`，可 add/update/remove；移除不用来源。 |
| `fr_set_writeback_keys` | `keys:["id","item"]`；若切换键将破坏既有主从引用则阻止。 |
| `fr_set_writeback_type` | `mode:"update"`；接受 insert、update、delete、intelligent。 |
| `fr_set_report_validation` | `rules:[{"name":"req","cell":"B1","operator":"not_empty","message":"不能为空"}]`；数值比较支持 =、<>、>、>=、<、<= 且需 value。按名称移除用 `action:"remove"`。 |
| `fr_manage_submit_events` | `event:{"action":"add","name":"after","job":{...}}`，job 是结构化内置提交器配置。可按名称 remove、按完整 order 执行 reorder，不接受任意 SQL 或 JS。 |

## 门禁与限制

- 仅生成内置提交配置；调用独立的 `mode="writeback"` 静态门禁核对相应的参数化 DML 形状。检查 SQL 不发送给数据库，也不写入模板。拒绝 DDL、多语句、注释绕过、无条件更新/删除、参数不符和自由拼接。历史校验入口保留整槽且已声明的参数形式；新配置仅按位置绑定进行检查。
- 自定义提交器、任意公式、复杂条件及无法证明的扩展仅供检查，不替换成简化 SQL。读取到校验失败仍提交的按钮会报告冲突。现有提交监听器只做静态检查，不触发。
- W001：字段、键、条件、顺序、参数或主明细冲突；W002：配置中含执行请求。P001/P002、C002、V001 仍生效。即使 `passed=true` 也只反映已执行的检查，不能用它断言真实写入正确。
- `py -3.12 -B -X utf8 scripts/check_cpt_release.py --project-deps --steps writeback config_stdio` 复测。其他命令、真实样本和限制见[兼容矩阵](COMPATIBILITY_1.0.0.md)。

参考：[内置 SQL 提交](https://help.fanruan.com/finereport/doc-view-3577.html)、[跨表引用](https://help.fanruan.com/finereport-tw/doc-view-550.html)、[多 Sheet 填报](https://help.fanruan.com/finereport/doc-view-551.html)。

