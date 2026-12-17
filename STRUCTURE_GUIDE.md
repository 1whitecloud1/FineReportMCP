# CPT 参数面板、工作表与区域（1.0.0）

## 复杂报表：先读再改

- **分页与分栏**：`fr_manage_pagination(viewlet, sheet=...)` 只读；传 `ranges={"header_rows":[1,2],"footer_columns":[9,10]}` 设置重复区域。行列从 1 开始，闭区间；同方向标题和结尾不可重叠。工作表分栏继续用 `fr_set_report_columns`。纸张、边距、文字页眉页脚和水印见[交付指南](DELIVERY_GUIDE.md)。
- **原生页码**：`fr_set_page_numbers` 只读时省略 `mode`；显式传 `current`、`total` 或 `current_total`。默认页脚右侧，`area=header` 可改页眉。只修改空白或可识别页码的指定位置，已有自定义内容不覆盖。完整页脚在授权环境下仍要复验。
- **移动端**：`fr_manage_mobile_layout` 的 `settings` 可指定 `canvas/zoom/full_screen/double_tap` 布尔开关，`horizontal/vertical` 为原生 0–4 整数。先读 `widget_order`，需要调整时传回完整的唯一控件名排列，不改变桌面坐标。缺失、重名、结构冲突或原有静态检查失败时不要强制另存。
- **子报表**：先 `fr_inspect_subreports` 追踪外部 CPT、参数和递归依赖，再用 `fr_set_subreport` 重绑已存在的对象。缺模板、无效参数、重复参数、动态公式无法确定或形成环时停止并查看 `R003` 诊断。
- **聚合块**：`fr_locate_report_block(viewlet, sheet, x, y)` 使用原生 FU 坐标，左上含、右下不含。返回重叠的所有块，复制时明确指定 `fr_manage_report_blocks` 的目标，禁止按第一个命中猜测。

修改时先加 `dry_run=true`，复核后指定未占用输出和 `expected_source_sha256`。各工具串行时，下一步输入取上一步另存的新模板，不要改原件。

以下沿用 0.14.0 操作说明，含 0.12.0 参数面板 9 项、0.13.0 工作表与区域 12 项。原有 `fr_upsert_param` 仍可用。

## 安全操作

1. 使用相对 `reportlets` 的路径。先用读取工具核对名称、ID、参数层级和引用。`related_fvs` 是**明确列出的相关文件**，不会自动遍历其他大屏或服务器。
2. 第一次修改传 `dry_run=true` 核对 `changed`、`warnings`、`validation` 和 `source_sha256`。确认后改为 `dry_run=false`，把原哈希传入 `expected_source_sha256`，另存到不存在的新文件。每一步均以**前一步返回的输出路径**为输入；文件间没有隐式会话。
3. 省略 `output_viewlet` 时按版本号选新名字；目标已存在、路径越界按 `P001` 拒绝；预检后源文件或外部依赖漂移按 `P002` 拒绝。`V001` 表示语义、引用、输入、变更范围或静态检查不通过。发生冲突时不生成半成品。
4. `validation.passed` 只代表静态和回读检查。`preview=not_verified` 不是已验证渲染、联动查询或填报。不要为通过测试删除旧条件、保护规则或事件。

## 参数面板（0.12.0）

| 工具 | 主要参数与行为 |
|---|---|
| `fr_inspect_param_panel` | `viewlet`，可选 `name`、`related_fvs`。查看面板尺寸、默认值、移动顺序、三层定义、SQL/公式/图表/链接/事件引用位置及歧义。指定大屏时必须指定参数名。 |
| `fr_add_param_widget` | `name, widget_type, options`；仅新增控件，不改 SQL。无面板时建立标准布局与查询按钮。 |
| `fr_edit_param_widget` | `name, changes`；只改指定配置，不偷偷换控件类。 |
| `fr_delete_param_widget` | `name, related_fvs?`；删除无引用的控件及其布局登记，不抹掉数据集或模板声明。存在引用或监听器时先拒绝，返回引用或事件清单。 |
| `fr_rename_param` | `name, new_name, related_fvs?`；统一改名已确认的声明、占位符、表达式、布局与控件查找。冲突、未解析 JS 或跨文件引用时阻止只改一侧。 |
| `fr_set_param_dictionary` | `name, dictionary`。静态 `{"items":[{"key":"JS","value":"江苏"}]}`；数据集 `{"dataset":"province","key":"id","value":"label"}`；公式 `{"formula":"=..."}`；树 `{"levels":[...]}`。独立传 `{"clear":true}` 清除。拒绝未知扩展。 |
| `fr_set_param_linkage` | `levels` 为 2 至 16 层，依次列出 `name, dataset, key, value`，可选 `default, label, allow_blank`。直接下级 SQL 必须已引用父参数；不造 SQL。循环、字段不明、默认值冲突或旧事件冲突均不发布。 |
| `fr_set_param_layout` | `layout` 支持 `width,height,visible,delay,widgets,order,mobile_order`。顺序须完整且无重名，包含已存在的查询按钮。 |
| `fr_manage_param_events` | `name,event,action,js?`；`add/edit/delete`。仅标准 JS 监听器，添加或修改先过静态门禁；不会在 MCP 服务器运行用户脚本。 |

`fr_upsert_param` 默认同步关联数据集、模板和控件三层。只更新指定层时，`layers` 传 `["dataset"]`、`["template","widget"]` 等非空子集；`dataset_name` 可明确指定一个数据集。只选控件层不隐式修改模板或 SQL。若各层原值有意不同，先检查再决定是否统一。

控件类型：`text`、`number`、`date`、`combo`、`combo_checkbox`、`tree_combo`、`tree`、`radio`、`checkbox`、`checkbox_group`、`button_group`、`button`。按钮组选用 FineReport 的具体 `RadioGroup` 类而不是不可实例化的基类。数字接受有限值；单复选框用布尔值；多选默认值为无重复、无空字符串、无逗号的字符串数组。日期格式支持 `yyyy-MM-dd`、`yyyy/MM/dd`、`yyyy-MM`、`yyyy`、`yyyy-MM-dd HH:mm:ss`，按 UTC+08:00 编解码。`null` 表示暂无默认值，`allow_blank` 独立控制是否允许留空。

`options` / `changes` 中，`label` 是标签，`bounds:{x,y,width,height}` 为像素，`visible,enabled,mobile` 分别管显隐、启用和移动端名单；树另有 `tree:{multiple,full_path,leaf_only}`；按钮组另有 `columns`。可配置的事件名为 `stopedit,afterinit,click,beforeedit,afteredit,change,focus,blur`，并非每一种控件都支持所有事件。

## 工作表与区域（0.13.0）

| 工具 | 用法与边界 |
|---|---|
| `fr_manage_sheets` | 默认 `inspect`，返回名称、ID、顺序、引用、分块、分栏与子表；`add/copy/rename/delete/reorder`。`sheet` 可传唯一名称或 ID，`order` 用完整名称列表。 |
| `fr_insert_rows`、`fr_delete_rows`、`fr_insert_columns`、`fr_delete_columns` | `start` 从 1 开始，`count` 默认 1，单次最多 10000。插入在指定行/列之前；参考公式、跨表引用、父格、合并、排序、条件、链接和图表区域。 |
| `fr_copy_range` | `region,destination,parts`。`sheet` 是来源工作表；可选 `target_sheet,source_viewlet`。`viewlet` 始终是当前要另存的**目标模板**。来源、目标不能混淆。 |
| `fr_move_range` | `sheet,region,destination`。只在同表移到空白区，同步内部和外部引用；不切开合并或已有区域公式。 |
| `fr_clear_range` | `region,sheet?,parts?`。默认只清值；可列 `value,style,conditions,links,widget`。清值不删除行列或移动坐标。 |
| `fr_find_replace` | `find` 查纯文本，传 `replace` 才替换。可限 `sheet,region`；不全局替换公式、SQL 或脚本。 |
| `fr_set_subreport` | `coord,sheet?` 读取现有外链子表。指定 `target` 重绑；`parameters` 每个子参数仅选 `{"cell":"A1"}`、`{"parameter":"p"}`、`{"value":"常量"}` 之一。不能新建子报表。 |
| `fr_manage_report_blocks` | `sheet,action,block?,name?,bounds?,order?`。聚合网格块可 `inspect/add/copy/rename/delete/layout/reorder`，新增或复制须完整提供 `x,y,width,height`，单位原生 FU。 |
| `fr_set_report_columns` | `columns:{direction,start,end,max,opposite_start?,opposite_end?}`。方向使用原生 0/1，位置从 1 开始。只针对普通工作表。 |

`parts` 明确列出 `value,style,merge,expand,conditions,widget,links,sort` 子集或单独 `all`。复制相对坐标，保留绝对锚点。跨模板时要求相关数据集定义、样式编号和资源可证明一致，拒绝不可确认的事件、控件、外链和子表。聚合块不走普通行列编辑。不支持安全改写的间接引用、外部引用、位置脚本、同名参数/坐标、分页保留区、权限范围等需先人工判断。没有原生 ID 的工作表使用工作簿内可重建的名称标识，改名时持久化；经第三方另存时仍需重读。

## 可复现例子

以下是测试入口 `scripts/smoke_structure.py` 用的合成 `base.cpt`，不是业务模板。Data 有 A1、B1；province、city、district 均包含 id、label 两列；city 的 SQL 已引用 `${province}`，district 的 SQL 已引用 `${city}`。逐条调用，只有明确给出 `output_viewlet` 的步骤生成临时副本。

```json
[
  {"tool":"fr_inspect_param_panel","arguments":{"viewlet":"base.cpt","name":"province"}},
  {"tool":"fr_set_param_linkage","arguments":{"viewlet":"base.cpt","levels":[{"name":"province","dataset":"province","key":"id","value":"label","default":"JS"},{"name":"city","dataset":"city","key":"id","value":"label","default":"NJ"},{"name":"district","dataset":"district","key":"id","value":"label","default":"XL"}],"output_viewlet":"guide_linked.cpt"}},
  {"tool":"fr_rename_param","arguments":{"viewlet":"guide_linked.cpt","name":"province","new_name":"region","output_viewlet":"guide_renamed.cpt"}},
  {"tool":"fr_manage_sheets","arguments":{"viewlet":"guide_renamed.cpt","action":"add","name":"Summary","output_viewlet":"guide_sheets.cpt"}},
  {"tool":"fr_insert_columns","arguments":{"viewlet":"guide_sheets.cpt","sheet":"Data","start":2,"count":1,"output_viewlet":"guide_shift.cpt"}},
  {"tool":"fr_copy_range","arguments":{"viewlet":"guide_shift.cpt","sheet":"Data","region":"A1","destination":"A2","parts":["value"],"output_viewlet":"guide_copy.cpt"}},
  {"tool":"fr_find_replace","arguments":{"viewlet":"guide_copy.cpt","sheet":"Data","find":"East","region":"A1:C2"}},
  {"tool":"fr_validate_template","arguments":{"viewlet":"guide_copy.cpt"}}
]
```

预期 Data 的 A1、A2 匹配 East，原 B1 移至 C1，Summary 不变。图表与写回沿用[图表指南](CHARTS_GUIDE.md)和[填报指南](WRITEBACK_GUIDE.md)。验证分母见[兼容矩阵](COMPATIBILITY_1.0.0.md)。

