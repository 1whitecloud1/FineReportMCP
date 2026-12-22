# CPT 参数联动与表样验收

重新连接使用本机 `run_mcp.py` 的 MCP 后，`fr_env_status` 应显示 179 个工具、5 个资源。工具名和输入以 `fr_tool_help` 返回的声明为准。下列示例的 `viewlet` 均为 reportlets 内的相对路径，请替换为实际模板名。

普通 CPT 的 `fr_validate_template` 已加入静态分页检查。动态报表需要按预期展开数复查，FRDemo 交叉表可只读统计多条明细的交叉点。参见[版面、分页和交叉表验收](LAYOUT_GUIDE.md)。

## 1. 核对文件和 SQL

先用 `fr_search_templates` 找到候选，再用 `fr_inspect_template` 核对数据集。存在多个同名或相近版本时，比对新工具返回的 `source_sha256`。静态工具只读模板，不访问预览服务。对候选 SQL 可直接调用 `fr_validate_sql_simplicity`，参数 `sql` 和 `viewlet` 二选一。

```json
{"viewlet":"example.cpt"}
```

`fr_validate_template` 的 CPT 结果含 `sql_simplicity`、`param_linkage` 和 `grid_logic`。任一项有 FAIL，整体验收就不通过。WARN 提示需结合表样判断的风险。静态检查不代替实际数据测试。

S14 识别带 GROUP BY 的同维度、同指标、同聚合函数的三列及以上 CASE 透视，以及同一条件中用嵌套 CAST 和字符串检索模拟多选的写法。优先用明细查询、科目横向扩展和分组汇总。普通业务计算和独立指标应保留。新提交的违规 SQL 会在写入前被拒绝。基础 SQL 检查将 S14 列为警告，允许维护继承旧 SQL 的控件。正式模板审计会单独列出简洁性失败的数据集。

S16 对每个 `CASE` 给出帆软原生替代建议。用 `fr_validate_sql_simplicity(sql=...)` 审查拟写的查询，或传 `viewlet` 复核现有 CPT。返回的 `case_count` 是判断数量，`missing_reasons` 是缺少说明的数量。`cases` 按出现次序列出数据集、行号、类别、建议、可调用工具和理由标注状态。超过 100 项时 `cases_truncated` 为真。

新写或改写 SQL 时，MCP 的 8 个 SQL 写入入口都会逐项检查保留理由，缺少说明时拒绝写入。历史模板中的缺失项只提示警告。静态检查无法证明理由和业务事实一致，也不会自动替换逻辑。替换后应核对分组、行数、合计及参数筛选。[查看选型表和注释示例](TOOL_GUIDE.md#帆软原生功能优先)。

## 2. 核对参数联动

`fr_validate_param_linkage` 自动推断数据集字典之间的引用。也可明确指定要检查的上下级。

```json
{"viewlet":"example.cpt","parent":"classno","child":"studentno","submit_mode":"any","require_parent":false}
```

- 仅当需求规定必须先选班级时才传 `require_parent=true`。默认允许班级为空时查全部。
- `submit_mode` 可选 `manual`、`auto`、`any`。多选编辑后自动查询会提示 L12。手动模式要求移除自动提交，保留清空下级的逻辑。
- L04 指出重复清空，L10 指出多个自动提交，L19 提示多选分隔符、数组返回或引号和 IN 不符，L20 提示提交早于清空，L21 提示多选值直接用于等号。
- `fr_set_param_linkage` 识别 afteredit、stopedit、change 的常见直接调用及变量引用。已识别的清空会进入 `changed[].reused_resets`。无法安全合并的事件需先检查，工具不会覆盖自定义脚本。静态识别不执行 JS，复杂条件和间接调用仍需实际操作确认。

## 3. 只读试算空选、单选、多选与切换

`fr_test_param_scenarios` 可自动选择唯一的上下级关系与主查询。有多个候选时可指定名称。

```json
{"viewlet":"example.cpt","parent":"classno","child":"studentno","dataset":"ds1","max_parents":10}
```

仅支持上级为单选、下级为单选或多选、两个字典和主查询均明确连接本机 FRDemo 的情况。主查询要返回上下级键。输出使用别名时传 `parent_column`、`child_column`。按需要传 `require_parent`，与静态检查保持一致。

使用本地 SQLite 只读快照，支持单条 SELECT、常见标量占位符和 `if(len(参数)==0,...)` 可选等值及 IN 条件。使用绑定值模拟筛选。不会执行帆软公式、浏览器事件或外部数据库查询。每次最多读取 5000 行，最多 128 列。默认取前 10 个上级，最多 30 个。查看 `sampled` 判断是否抽样。

结果包含每个场景的行数、下级选项数以及切班前后行数。工具核对所属上级、字典和结果键集、各键行数及多选子集，允许同一学生有多科明细。默认按字典应与主查询覆盖同一范围检验。若业务允许字典包含无数据选项，需单独核实差异。工具不校验每个成绩数值。外部连接、额外参数、样本不足或不支持的表达式均不能视为已通过。

## 4. 核对明细与分组要求

`fr_validate_grid_logic` 检查显式父格、引用环、可确定的字段绑定、扩展和跨数据集关联。G09 表示字典键参与过滤但未直接绑定到单元格。要将必需列缺失判为失败，用 `fr_validate_requirements` 明确表样。

```json
{
  "viewlet":"example.cpt",
  "required_columns":["ds1.CLASSNO","ds1.STUDENTNO","ds1.NAME"],
  "required_headers":["学号","姓名"],
  "required_widgets":["classno","studentno"],
  "required_groups":{"ds1.CLASSNO":"vertical","ds1.COURSE":"horizontal"}
}
```

四项要求至少传一项。可传 `sheet` 限定工作表。列按直接绑定匹配，表头按静态文字匹配，分组按数据列的分组模式和扩展方向匹配。SQL 中选出了学号，或参数面板显示了学号，都不能替代明细单元格绑定。公式生成的标题或动态科目请通过预览核对。

## 5. 在线 CSV 验收

`fr_preview_verify` 会向已配置的帆软服务发起实际预览。以下示例适用于一行表头、两行数据的平面明细表。

```json
{
  "viewlet":"example.cpt",
  "params":{"classno":"Class1","studentno":"1,2"},
  "expected_rows":3,
  "expected_headers":["学号","姓名"],
  "expected_values":{"学号":["1","2"]}
}
```

`expected_rows` 统计包含标题、表头和合计的全部非空行。列名须在同一行，`expected_values` 按该表头下的非空字符串集合精确比较，不比较顺序。未指定预期值时只检查响应、非空结果和已识别的公式异常。离线、跳转登录或返回 HTML 时，`status=not_verified`。CSV 验收不涵盖样式、鼠标交互及控件弹出效果。
