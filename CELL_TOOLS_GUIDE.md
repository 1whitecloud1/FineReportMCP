# FineReport MCP 1.0.0 单元格与悬浮元素使用指南

## 另存前检查

`fr_inspect_grid` 和 `fr_inspect_cell_properties` 同时报告数据列绑定与过滤、排序和汇总摘要。重绑未指定的字段会保留，显式聚合仅支持 `sum/count/average/min/max`。字段引用无法证明安全、原过滤丢失或未请求的汇总变化会阻止整批写入。预检通过后检查源哈希及 `change_set`，只有另存成功才会有实际发布回执；`fr_diff_template` 可以独立复核前后两份模板。

检查大表时按工作表或分块限定行列范围，再分段读取。不要把达到返回上限的结果当作检查完整工作簿。原生排序、真实显示仍需分别验收。

注册名示例 `finereport`。原 0.8.0 的 49 个工具和 2 个资源仍在 1.1.0 的 179 个工具和 5 个资源中。以下 15 个工具面向 `.cpt`，其中 3 个只读、12 个另存新文件。FVS 组件请用 `fr_inspect_fvs` 和 `fr_edit_fvs`。数据集管理另见[数据集指南](DATASETS_GUIDE.md)。

## 在 Codex 中开始

可以直接把这段话发给 Codex。

> 用 finereport 检查 `fr_env_status`，确认 `mcp_version` 是 1.1.0。只读检查 `MCP示例/地区销量汇总.cpt` 的 A1，告诉我它是否合并、引用了谁、有没有控件和超链接，再列出本页悬浮元素。不要打开设计器。

检查完再下达修改指令。

> 将 A1 加粗，设为 14 磅，底边用深蓝色。另存下一版并回读，同时核对其他共用样式的格子没有变化。对比原版和新版的 `fr_validate_template`，把新增问题和原有问题分开列出。

若连接仍显示旧工具，重新连接 `finereport` 或新开会话。入口是 `D:\FineReportMCP\run_mcp.py`。`release_version` 是新建模板的 XML 配置值，版本判断请看 `mcp_version`。本机环境配置见[快速使用指南](LOCAL_GUIDE.md)。

### 通用参数与写入规则

每节的函数签名列出全部顶层参数。`=null`、`=false` 和 `=0` 表示可省略及其默认值，其他参数必填。调用使用具名参数。布尔值用 JSON 的 `true` / `false`，传入的配置对象只包含本节支持的键。

| 参数 | 类型和用法 |
|---|---|
| `viewlet` | 已存在的 CPT 相对路径字符串。从 `reportlets` 开始，用 `/` 分隔，不能使用绝对路径或 `..`。 |
| `coord` | 单格 A1 坐标字符串，如 `B2`。合并区域只接受左上角。属性、样式、形态、链接、控件和条件可在空白处建格。检查、排序、字典、校验要求目标格已存在。 |
| `sheet` | 工作表名字符串，省略时取第一张。具名查找要求唯一。 |
| `block` | 聚合报表的网格块序号，整数，从 0 开始。普通表用 0。悬浮元素属于工作表，不传此参数。 |
| `output_viewlet` | 新 CPT 相对路径字符串。省略时自动生成下一版，如 `_v2.cpt`。拒绝覆盖，包括源文件。 |

写入成功返回 `ok`、`source_viewlet`、`output_viewlet`、`sheet`、`block`、`warnings` 及修改摘要。**连续编辑时把上次返回的 `output_viewlet` 用作下次 `viewlet`**。每次写出前执行 XML 序列化回读和语义检查。批量操作中一项失败，本次调用不发布文件，之前成功另存的版本仍在。写完可用第 1、7、15 节的只读工具复查，再用 `fr_validate_template` 做整份模板审计。语义检查通过的模板仍可能含原有 SQL 问题。

### 运行下方示例

每个 JSON 块都是 MCP `tools/call` 的 `params` 对象，`name` 指定工具，`arguments` 是传给它的参数。可让 Codex 按顺序调用，或用文末 `smoke_cells.py --registered` 在临时目录重放。手工执行会在模板根目录生成 `单格00.cpt` 至 `单格12.cpt`。如有同名文件，请整组改名。例子用两行静态数据演示配置，不依赖数据库、外部图片或网络请求。

先用原有工具 `fr_build_cpt` 新建练习报表。

```json
{"name":"fr_build_cpt","arguments":{"output_viewlet":"单格00.cpt","spec":{"cells":[{"coord":"A1","text":"地区"},{"coord":"B1","text":"金额"},{"coord":"C1","text":"状态"},{"coord":"A2","text":"华东"},{"coord":"B2","formula":"=120-150"},{"coord":"C2","text":"0"}]}}}
```

## 1. 单元格属性面板 · `fr_inspect_cell_properties`

`fr_inspect_cell_properties(viewlet, coord, sheet=null, block=0)`

> 看一下 B2 的原值、公式、形态和扩展方向，有没有填报控件？

```json
{"name":"fr_inspect_cell_properties","arguments":{"viewlet":"单格00.cpt","coord":"B2"}}
```

返回 `cell` 原始属性、`content` 内容或绑定、`properties` 扩展及父格、`style`、`display`、`widget`、`sort`、`conditions` 和 `hyperlinks`。控件摘要包含字典、校验和事件名。纯文本最多显示 4096 字符，自定义字典最多展示前 100 项并给出总数。不计算公式，也不返回图片二进制。

## 2. 扩展、父格、打印与高级属性 · `fr_set_cell_properties`

`fr_set_cell_properties(viewlet, coord, properties, sheet=null, block=0, output_viewlet=null)`

> 把 A2 设为纵向扩展，允许纵向伸展，禁止横向伸展，按内容调整行高。

```json
{"name":"fr_set_cell_properties","arguments":{"viewlet":"单格00.cpt","coord":"A2","properties":{"expand":"vertical","horizontal_stretch":false,"vertical_stretch":true,"adjust":"height","tooltip":"销售地区","print_zero":false},"output_viewlet":"单格01.cpt"}}
```

`properties` 为非空对象。未指定的属性保留。

| 键 | 可用值 |
|---|---|
| `expand` | `none` 不扩展、`vertical` 纵向、`horizontal` 横向。 |
| `left_parent`、`top_parent` | `default` 恢复默认、`none` 无父格，或同一网格中已存在的坐标。拒绝自引用、显式父格循环和缺失的目标。 |
| `horizontal_stretch`、`vertical_stretch` | 两个独立布尔值，与扩展方向分别保存。 |
| `multiple`、`adjust` | 倍数为 1–10000 的整数。自适应为 `default`、`none`、`height` 或 `width`。 |
| `tooltip` | 提示文字字符串，`null` 清除。 |
| `preview_content`、`print_content`、`print_zero` | 布尔值，分别控制预览内容、打印内容、打印零值。 |
| `preview_background`、`print_background`、`hide_overflow` | 布尔值，分别控制预览背景、打印背景、隐藏溢出文本。 |
| `page_before`、`page_after` | 布尔值，在行前或行后分页。分页效果依赖实际纸张及输出设置。 |

## 3. 样式和独立边框 · `fr_set_cell_style`

`fr_set_cell_style(viewlet, coord, style, sheet=null, block=0, output_viewlet=null)`

> B2 设为 14 磅、加粗、右对齐，按两位小数显示，只改底边。

```json
{"name":"fr_set_cell_style","arguments":{"viewlet":"单格01.cpt","coord":"B2","style":{"font_size_pt":14,"bold":true,"align":"right","format":"decimal","borders":{"bottom":{"style":2,"color":"#164C78"}}},"output_viewlet":"单格02.cpt"}}
```

`style` 为非空对象。先复制目标格所用样式，再注册或复用相同样式，其他共用旧样式的格子保留原样。

| 键 | 可用值 |
|---|---|
| `font`、`font_size_pt`、`size` | 字体名，推荐用 `font_size_pt` 直接传磅数。也可单独用 `size` 传带单位的字号或 1–6000 的原生整数，每单位 1/8 磅。12 磅对应 96，15 磅对应 120。 |
| `bold`、`italic`、`underline` | 布尔值。 |
| `align`、`valign` | 水平 `left/center/right` 或 `2/0/4`。垂直 `top/middle/bottom` 或 `1/0/3`。数字形式用整数。 |
| `fg`、`bg` | 字色、背景色。颜色用 `#RRGGBB` 或有符号 32 位整数。`bg:null` 清除背景。 |
| `format` | `int`、`integer`、`currency`、`decimal`、`percent_0`、`percent_1`、`percent_2` 或数字格式串。`null` 清除格式。 |
| `date_format` | 日期格式串，如 `yyyy-MM-dd`。与 `format` 互斥。自定义格式的最终效果需实机确认。 |
| `border`、`border_color` | 四边统一设置。开关为布尔值，关闭时不能传统一边框色。只传统一颜色也会重建四边。 |
| `borders` | 按边设置 `top/bottom/left/right`，每边可传 `style` 线型整数 0–13 及 `color`。先应用统一设置，再应用指定边。 |

## 4. 形态 · `fr_set_cell_display`

`fr_set_cell_display(viewlet, coord, kind, options=null, sheet=null, block=0, output_viewlet=null)`

> B2 显示金额线，整数 8 位、小数 2 位，保留原公式。

```json
{"name":"fr_set_cell_display","arguments":{"viewlet":"单格02.cpt","coord":"B2","kind":"currency","options":{"int_part":8,"deci_part":2},"output_viewlet":"单格03.cpt"}}
```

`kind` 是形态名称，会替换旧形态，保留原单元格值。`default`、`html`、`image` 不接收额外选项，图片形态要求原值适合显示图片。`formula` 在 `options.formula` 传非空公式，可带前导 `=`。`dictionary` 在 `options` 直接传第 12 节的自定义、数据集或公式字典，不接收 `levels` 和 `clear`。`currency` 的 `int_part` 为整数 1–30，默认 5，`deci_part` 为整数 0–12，默认 2。要去掉形态，用 `default`。

## 5. 扩展后排序与可点击表头 · `fr_set_cell_sort`

`fr_set_cell_sort(viewlet, coord, rules, header=null, clickable=false, sheet=null, block=0, output_viewlet=null)`

> 对 A2 的扩展结果先按金额降序，再按地区升序，允许点击 B1 排序。

```json
{"name":"fr_set_cell_sort","arguments":{"viewlet":"单格03.cpt","coord":"A2","rules":[{"coord":"B2","order":"desc"},{"coord":"A2","order":"asc"}],"header":"B1","clickable":true,"output_viewlet":"单格04.cpt"}}
```

`rules` 是按优先级排列的对象数组。每项至少传 `coord` 或 `order`，默认使用当前格和 `asc`，降序用 `desc`。列不能重复。`header` 用一个已有表头坐标，合并表头取左上角。`clickable=true` 必须指定表头。排序目标及引用格均须存在。本次设置整体替换旧排序，包括旧式 `SortFormula`。传 `rules:[]` 且省略表头可清除排序。已对照本机 4 处真实可点击排序结构。运行时的排序结果和交互还需有授权的环境验证。

## 6. 超级链接 · `fr_manage_hyperlinks`

`fr_manage_hyperlinks(viewlet, coord, operations, sheet=null, block=0, output_viewlet=null)`

> 点击 B2 时弹窗打开练习母版，传入 A2 的地区，另加一个网页入口。

```json
{"name":"fr_manage_hyperlinks","arguments":{"viewlet":"单格04.cpt","coord":"B2","operations":[{"op":"add","name":"明细","spec":{"type":"report","reportlet":"单格00.cpt","params":{"地区":"=A2"},"target":"_dialog","width":800,"height":500,"dialog_title":"地区明细","show_pi":false}},{"op":"add","name":"说明","spec":{"type":"web","url":"https://example.org/","target":"_blank"}}],"output_viewlet":"单格05.cpt"}}
```

### 超链接和条件属性共用操作

`operations` 为非空数组，按顺序处理。使用已有名称时应精确匹配。新增名称忽略大小写查重。只修改当前单元格内的列表。

| `op` | 同一对象中的其他必填键 | 作用 |
|---|---|---|
| `add`、`update` | `name`、`spec` | 新增或完整替换一个定义。更新时需重新给出要保留的设置。 |
| `copy`、`rename` | `name`、`new_name` | 复制到末尾或原位改名。 |
| `move` | `name`、`position` | 将指定项移至第几个位置，从 1 起，不能超出列表。 |
| `delete` | `name` | 删除一项。 |
| `clear` | 无 | 清空此格的该类列表。 |

### 链接 spec

- `type:"report"` 为默认值。`reportlet` 必填，使用 CPT、FRM 或 FVS 相对路径。`show_pi` 布尔值控制参数界面，默认 `true`。只有报表的 `_dialog` 可设置 `dialog_title`，省略时采用链接名。目标文件本机不存在时产生警告，需核实部署位置。示例只演示传参，目标报表需要另行配置同名参数才能用它筛选。
- `type:"web"` 必填 `url`，只接受不含账号信息的 HTTP 或 HTTPS 地址。支持弹窗目标和尺寸，不支持自定义弹窗标题。工具不会请求链接地址。
- 报表和网页均接受 `target`，可选 `_blank`（默认）、`_self`、`_dialog`、`_parent`、`_top`。`width`、`height` 是 1–30000 的整数，弹窗默认 1280×760，其他默认 900×600，最终窗口由客户端决定。
- `type:"js"` 必填 `code` 脚本字符串，例如 `{"type":"js","code":"var amount = 1;"}`。新增、更新和复制 JS 链接时执行原有 JS 静态检查。安装 Node 时还会检查语法。FAIL 阻止本次另存。工具不执行脚本，不模拟点击。
- 三种链接均可传 `params` 对象。键为参数名，值为字符串、有限数字或布尔值，按文本保存，以 `=` 起始的字符串按公式保存。

## 7. 悬浮元素列表 · `fr_list_float_elements`

`fr_list_float_elements(viewlet, sheet=null)`

> 列出本页悬浮元素，告诉我哪些是图表、绑定了哪个数据集、谁在最上面。

```json
{"name":"fr_list_float_elements","arguments":{"viewlet":"单格05.cpt"}}
```

返回 `count` 和从底到顶的 `elements`。每项有 `name`、`kind`、`position`、`x/y/width/height`、`style_idx` 和链接名称。文本附前 4096 个字符，图表附可识别的 `bindings`。空页返回空列表。位置按 96 dpi 像素换算，每像素 38100 FU。`position=1` 是最底层，最大值是最顶层。

## 8. 插入悬浮元素 · `fr_add_float_element`

`fr_add_float_element(viewlet, name, kind, spec, sheet=null, output_viewlet=null)`

> 在工作表左边 260 像素、上边 12 像素处放一条蓝色的金额说明。

```json
{"name":"fr_add_float_element","arguments":{"viewlet":"单格05.cpt","name":"金额说明","kind":"text","spec":{"text":"金额单位为元","x":260,"y":12,"width":160,"height":32,"style":{"fg":"#164C78","bold":true}},"output_viewlet":"单格06.cpt"}}
```

`name` 是本页唯一名称。`spec` 根据 `kind` 选择来源。

| `kind` | 参数与限制 |
|---|---|
| `text` | `text` 字符串。 |
| `image` | `image_path` 指向 PNG/JPEG。用 `reportlets` 下的相对路径或允许目录内的绝对路径。另一个允许目录为 `FR_EXCEL_DIR`。单图不超过 6 MiB、1600 万像素，编码后不超过 800 万字符。以 PNG 嵌入。 |
| `chart` | `source_coord` 图表单元格或 `source_name` 悬浮图表，二选一。单元格来源可指定 `source_block`，默认 0。需要现成的图表母版。 |
| `copy` | `source_name` 指定要复制的悬浮元素，保留原有内容并复制样式。 |

通用可选键为 `x`、`y`（0–50000）、`width`、`height`（1–50000），单位为像素。新建默认 `(0,0)` 和 `240×80`，使用 `source_name` 时继承原位置与尺寸。`position` 从 1 开始，默认追加到最上层。`style` 采用第 3 节的样式对象，或用 `style_idx` 指定本模板已有样式的非负整数索引，两者互斥。

图表和复制可选 `source_viewlet`、`source_sheet`。不指定母版时默认当前模板和目标表，显式给出母版但省略表名时取母版首表。复制不会自动迁移数据集。目标应有对应数据集，或用 `binding` 指到已有数据集。

`binding` 仅适用于图表。`index` 是绑定序号，从 0 开始，默认 0。至少指定 `dataset`、`category`、`series`、`values` 中的一项。前 3 个为名称，`values` 为非空字段名数组。`OneValueCDDefinition` 允许 `series` 和单个度量，`MoreNameCDDefinition` 用多个度量定义系列。示例配置为 `{"source_coord":"D4","binding":{"index":0,"dataset":"销量","category":"地区","values":["销量"]}}`。绑定检查无法证明字段在实际查询中有效，预计算数据与插件图表需另行复核。

## 9. 悬浮元素属性与层级 · `fr_edit_float_element`

`fr_edit_float_element(viewlet, name, changes, sheet=null, output_viewlet=null)`

> 把金额说明改名为单位提示，更新文字并置底。

```json
{"name":"fr_edit_float_element","arguments":{"viewlet":"单格06.cpt","name":"金额说明","changes":{"new_name":"单位提示","text":"单位：元","y":20,"position":1},"output_viewlet":"单格07.cpt"}}
```

按 `name` 唯一定位。`changes` 非空，支持 `new_name`、`x`、`y`、`width`、`height`、`position`、`style`、`style_idx`，也可按原类型修改 `text`、`image_path` 或 `binding`，规则同第 8 节。不能借此变更元素类型。重命名后需复查名称相关的脚本和联动。

## 10. 删除悬浮元素 · `fr_delete_float_element`

`fr_delete_float_element(viewlet, name, sheet=null, output_viewlet=null)`

> 删除刚才的单位提示，另存后重新列出元素，确认其他对象没变。

```json
{"name":"fr_delete_float_element","arguments":{"viewlet":"单格07.cpt","name":"单位提示","output_viewlet":"单格08.cpt"}}
```

仅删除一项，名称不存在或无法唯一定位时拒绝。返回 `deleted` 和联动复核提示。不会自动修订其他工作表、外部模板或动态脚本中的引用。

## 11. 控件设置 · `fr_set_cell_widget`

`fr_set_cell_widget(viewlet, coord, widget_type, options=null, sheet=null, block=0, output_viewlet=null, replace=false)`

> 把 C2 设为名叫“处理状态”的下拉框，保留单元格原值。

```json
{"name":"fr_set_cell_widget","arguments":{"viewlet":"单格08.cpt","coord":"C2","widget_type":"combo","options":{"name":"处理状态","description":"选择审核结果"},"output_viewlet":"单格09.cpt"}}
```

所有控件的 `options` 均可传 `name` 唯一名称和 `description` 描述字符串。名称在工作簿中忽略大小写查重。下表列出额外选项。

| `widget_type` | 设计器控件 | 额外选项 |
|---|---|---|
| `text`、`textarea`、`number` | 文本框、文本域、数字框 | `watermark` 提示字符串 |
| `date` | 日期 | 无 |
| `combo`、`combo_check` | 下拉框、下拉复选框 | 字典另见第 12 节 |
| `checkbox` | 复选框 | 无 |
| `radio`、`checkbox_group` | 单选按钮组、复选按钮组 | 字典另见第 12 节 |
| `tree_combo`、`tree` | 下拉树、树控件 | `leaf_only` 仅选叶节点、`full_path` 返回完整路径，均为布尔值 |
| `file` | 文件上传 | `max_files` 为 1–100 的整数，新建默认 1 |
| `button` | 按钮 | `label` 按钮文字，新建默认“按钮” |

同类修改保留事件和未更改的配置。换类型或用 `widget_type:"none"` 移除已有控件时，必须指定 `replace:true`，原控件的字典、校验和事件会一并移除。移除时省略 `options`。这里只写单元格控件，不处理参数面板，也不执行上传或填报提交。

## 12. 控件数据字典 · `fr_set_widget_dictionary`

`fr_set_widget_dictionary(viewlet, coord, dictionary, sheet=null, block=0, output_viewlet=null)`

> 状态实际值是 0 和 1，显示为“待审核”和“已通过”。

```json
{"name":"fr_set_widget_dictionary","arguments":{"viewlet":"单格09.cpt","coord":"C2","dictionary":{"items":[{"key":"0","value":"待审核"},{"key":"1","value":"已通过"}]},"output_viewlet":"单格10.cpt"}}
```

适用 `combo`、`combo_check`、`radio`、`checkbox_group`、`tree_combo`、`tree`。每次完整替换字典。`dictionary` 只选以下一种写法。

| 类型 | 参数及限制 |
|---|---|
| 自定义 | `items` 为非空数组，每项有 `key` 实际值和 `value` 显示值。支持数字和字符串，按字符串保存，键不可为空或重复。 |
| 数据集 | 如 `{"dataset":"地区表","key":"地区编码","value":"地区名"}`。要求模板中有唯一同名数据集。内置表额外检查两个字段是否唯一存在，其他数据源请先自行核对返回列。 |
| 公式 | 如 `{"formula":"=A1"}`，可省略前导 `=`。原生读取已验证，具体公式的求值结果取决于报表上下文。 |
| 分层树 | `levels` 是非空字典数组，每项使用以上三种字典之一，按顺序建立各层。仅两种树控件可用。树不传 `levels` 时只接受数据集字典。 |
| 清除 | 单独传 `{"clear":true}`。 |

`fr_rename_dataset` 同步识别具名字典、树各层和可静态识别的公式引用，包括旧式 `SortFormula` 和 `FormulaDict`。动态拼接的数据集名需要人工检查。

## 13. 填报校验 · `fr_set_widget_validation`

`fr_set_widget_validation(viewlet, coord, validation, sheet=null, block=0, output_viewlet=null)`

> 状态不能为空，未选择时提示“请选择处理状态”。

```json
{"name":"fr_set_widget_validation","arguments":{"viewlet":"单格10.cpt","coord":"C2","validation":{"required":true,"message":"请选择处理状态"},"output_viewlet":"单格11.cpt"}}
```

`validation` 为非空对象。先建控件。支持第 11 节除 `button` 和 `checkbox` 外的 11 种控件。

- `required` 为布尔值，`message` 为错误提示字符串。
- `text` 和 `textarea` 另支持 `regex`，如 `"^[0-9]{6}$"`，`null` 清除。写入前用 Python 正则编译检查语法，Java 或网页端的匹配行为可能不同。
- `number` 另支持 `min` 和 `max`（−1e308 至 1e308 的有限数字）、`integer_digits`（整数 1–30）、`decimal_places`（整数 0–30）、`allow_negative` 和 `allow_decimals`（布尔值）。这些数字框专属键可用 `null` 清除。最小值不能大于最大值，禁止负数时最大值不能小于零。

## 14. 条件属性 · `fr_manage_cell_conditions`

`fr_manage_cell_conditions(viewlet, coord, operations, sheet=null, block=0, output_viewlet=null)`

> 金额为负且状态为待审核时，改用红字和浅红背景，并把这条规则排到第一位。

```json
{"name":"fr_manage_cell_conditions","arguments":{"viewlet":"单格11.cpt","coord":"B2","operations":[{"op":"add","name":"负数待审","spec":{"when":{"all":[{"op":"<","value":0},{"formula":"=C2=\"0\""}]},"actions":{"fg":"#A4152A","bg":"#FCE8E8","border":1,"border_color":"#AA3344"}}},{"op":"move","name":"负数待审","position":1}],"output_viewlet":"单格12.cpt"}}
```

`operations` 支持第 6 节的七种操作。`add/update` 都需完整 `spec`，包含 `when` 和 `actions`。

| `when` 结构 | 语义 |
|---|---|
| `op` 和 `value` | 对当前值比较。可选 `=`、`==`、`!=`、`<>`、`>`、`>=`、`<`、`<=`。值可以是字符串、32 位有符号整数、有限小数或布尔值。 |
| `formula` | 非空条件公式字符串。允许前导 `=`，写入条件节点时移除一个前导等号。 |
| `all` 或 `any` | 非空子条件数组，分别表示 AND 或 OR。可嵌套，根为第 0 层，最深第 8 层。 |

`actions` 至少指定一个键。`fg` 和 `bg` 采用第 3 节颜色。`font`、`size`、`bold`、`italic` 中任意一项会生成完整条件字体，默认 `Microsoft YaHei UI`、72、常规字重、非斜体。仅改字色可单独传 `fg`。`border` 为四边线型整数 0–13，`border_color` 为颜色，指定其中一个时另一项默认 1 或黑色。`hide_row`、`hide_column` 仅接受 `true`，不能和同方向的 `row_height`、`column_width` 同传。尺寸范围 0–50000 像素，0 表示隐藏。取消隐藏请更新或删除对应动作所在的规则。

## 15. 引用与交互检查 · `fr_inspect_cell_interactions`

`fr_inspect_cell_interactions(viewlet, coord, sheet=null, block=0)`

> 查 B2 的公式、条件、链接传参和引用关系，核实跳转的本地目标是否存在。

```json
{"name":"fr_inspect_cell_interactions","arguments":{"viewlet":"单格12.cpt","coord":"B2"}}
```

- `references` 是当前格引用的坐标。`referenced_by` 是同一网格中引用它的前 200 个格，`referenced_by_count` 为总数。`unlisted_cells` 表示没有显式单元格节点的引用，空白格也可能正常。
- `datasets` 为识别到的数据集，`missing_local_datasets` 表示未在本模板定义的显式引用。`hyperlinks` 中的 `local_target_exists` 检查本地报表文件是否存在。
- `properties`、`formula`、`display`、`sort`、`conditions`、`widget` 给出父格、公式、形态、排序、条件、字典和事件名等信息。示例中 B2 应同时引用 A2 和 C2。查看 C2 可检查下拉字典和必填提示。
- 静态分析只提取区域端点，无法完整推导跨表关系、动态脚本、默认父格、运行时参数和插件联动。

## 本机验收记录

2026 年 12 月 15 日，在 Windows、FineReport 11.5.16、Python 3.12.7 环境测试。使用项目虚拟环境中的 Pillow 12.3.0，安装时按 PyPI 发布的 SHA256 校验 wheel。模板写入测试均使用临时目录或副本。

| 验证层次 | 本次结果 |
|---|---|
| 全量 pytest | 131 项通过，其中原有 57 项、本版新增 74 项。覆盖异常参数、越界路径、合并冲突、缺失引用、同名项、共享样式隔离、父格循环、控件事件保留及数据集改名等。 |
| 注册启动入口 | `finereport` 实际 stdio 握手返回 0.8.0、49 个工具及 2 个资源。原有 14 个数据集管理工具和本版 15 个工具均实际调用。 |
| 新工具 stdio | 使用 `多列动态扩展后排序.cpt` 临时副本和独立对照模板，共检查 14 次另存和回读。源文件内容保持一致。排序母版原有 SQL 审计问题 S01、S02 保持不变，数据集节点未变，对照模板通过全量审计。 |
| 本指南示例 | 按顺序执行 16 个 JSON 调用，创建和回读 13 个文件。核对每一步已存在文件内容、最终字典、必填、依赖和元素数。`单格12.cpt` 通过全量审计。 |
| FineReport JAR 和自带 JRE | `CheckNativeCells.java` 在无头模式下通过 22 组检查，涵盖样式、条件、链接、图片、层级、GUI 属性、扩展、形态、13 类控件和公式字典。验证对象为工具生成的原生 XML 片段。 |
| 条件与悬浮元素 | 用原生条件对象对实际输入计算六种比较以及 AND/OR。比较码 0–5 对应等于、不等于、大于、大于等于、小于、小于等于，连接码 0 为 AND、1 为 OR。读回图片宽高及像素颜色，通过工作表置顶、置底操作核对排序。 |
| 原生链接和控件 | 核对报表路径、参数数目、弹窗标题与尺寸、网页地址与目标、JS 内容。检查控件名称、必填和错误提示、文本正则、数字限制及字典。旧版原生数据集读取脚本也通过。 |
| 新版 CPT 批量测试 | 1,553 份真实模板，1,550 份临时副本成功改提示并回读，3 份原有网格问题触发 C02，意外失败 0。读取 187 个悬浮元素，复制 1 份单元格图表并核对绑定。重建的 4 处可点击排序与母版 XML 规范化后一致。 |
| 旧版批量回归 | CPT 冻结窗格修改同样通过 1,550 份，拦截 3 份。FVS 页面改名、回读和资源比对 223/223 通过。全库索引解析错误 0。 |
| 数据集回归 | 2,937 个数据集、9,172 处静态引用。1,453 个内置表中 1,451 个解码和回写核对通过。`年度财务分析报告.cpt` 和 `cloud.fvs` 中各有一个表因原列数不符被拦截。 |

C02 涉及 `WorkBook3.cpt` 和两份同名的 `每日资金收支余分析-phone（深色）.cpt`。批量统计仅代表脚本执行的指定操作。原生日志有 Windows 不支持 POSIX 文件属性的日志配置提示，测试断言通过、进程正常退出。

**尚未验证的范围**包括有授权环境中的实际排序和点击行为、界面渲染、真实打印分页、文件上传、表单提交和动态脚本联动。预览服务在线，两个示例的预览请求均返回 `requires_login=true`。未尝试登录或绕过授权。需要确认业务效果时，请在有正常权限的环境中预览另存版本。

### 复现测试

在项目根目录通过 PowerShell 执行。`--registered` 读取本机已注册的 stdio 命令和参数。单元格脚本会先确认服务指向临时模板目录，再执行写入。原生检查需要 `javac` 可用和本机 FineReport 的 JAR、JRE。批量脚本需要本机样例库。

```powershell
Set-Location -LiteralPath D:\FineReportMCP
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$python = '.\.venv\Scripts\python.exe'
& $python -B -X utf8 -m pytest -q --tb=short
& $python -B -X utf8 scripts\smoke_cells.py --registered
& $python -B -X utf8 scripts\verify_cells.py
& $python -B -X utf8 scripts\verify_cell_library.py
& $python -B -X utf8 scripts\smoke_stdio.py
& $python -B -X utf8 scripts\smoke_datasets.py --registered
& $python -B -X utf8 scripts\verify_native.py
& $python -B -X utf8 scripts\verify_datasets.py
& $python -B -X utf8 scripts\verify_library.py cpt
& $python -B -X utf8 scripts\verify_library.py fvs
& $python -m pip check
git diff --check
```

