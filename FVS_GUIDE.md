# FVS 页面、组件与资源（1.0.0）

## 历史 FRM 迁移检查

`fr_audit_frm(viewlet)` 对既有 FRM 做只读结构、SQL 和 JS 审计。`fr_diff_frm_to_fvs(frm_viewlet, fvs_viewlet)` 需要两份已经存在的文件，以名称和出现次数分别比较页面、控件、参数、事件，并列出损坏引用。不新建 FRM、不执行转换，不运行事件；同名不能证明功能等价，所以返回 `status=partial`。只有合成样本，真实迁移尚未验证。

## FVS 工作流

组件联动检查与私有表格定点编辑参见 [交付指南](DELIVERY_GUIDE.md)。仅指定目标 .ec 的绑定可以改变；改动其他表的字段或过滤会阻止另存。`fr_validate_native` 返回 `fr_json_only` 表示 Java 读过 JSON，并非 Duchamp 页面加载通过。

操作对象是相对 `reportlets` 目录的 `.fvs`。原有 `fr_inspect_fvs`、`fr_build_fvs`、`fr_edit_fvs` 保留。新增的九项用于结构管理，不提供发布、真实查询、任意 XML 或脚本入口。

## 从空白页到可独立修改的两页看板

以下 10 次调用使用自带的两行数据，不查业务库。文件名必须尚不存在；首次尝试业务模板时请先用 `dry_run=true`，检查 `source_sha256` 后将其填入 `expected_source_sha256` 再另存。每一步都将前一步的输出作为输入。

```json
[
  {"tool":"fr_create_blank_fvs","arguments":{"output_viewlet":"guide_blank.fvs","width":1280,"height":720,"page_name":"总览"}},
  {"tool":"fr_create_dataset","arguments":{"viewlet":"guide_blank.fvs","dataset_name":"sales","kind":"embedded","spec":{"columns":["area",{"name":"amount","type":"int"}],"rows":[["East",12],["West",18]]},"output_viewlet":"guide_sales.fvs"}},
  {"tool":"fr_add_fvs_widget","arguments":{"viewlet":"guide_sales.fvs","widget_type":"title","name":"标题","content":{"text":"销售总览"},"layout":{"x":40,"y":20,"width":480,"height":60},"output_viewlet":"guide_title.fvs"}},
  {"tool":"fr_add_fvs_widget","arguments":{"viewlet":"guide_title.fvs","widget_type":"indicator","name":"指标卡","content":{"title":"分区金额","data":{"dataset":"sales","category":"area","values":["amount"]}},"layout":{"x":40,"y":100},"output_viewlet":"guide_kpi.fvs"}},
  {"tool":"fr_add_fvs_widget","arguments":{"viewlet":"guide_kpi.fvs","widget_type":"table","name":"明细","content":{"rows":[["区域","金额"],["East",12],["West",18]]},"layout":{"x":450,"y":100},"output_viewlet":"guide_table.fvs"}},
  {"tool":"fr_manage_fvs_pages","arguments":{"viewlet":"guide_table.fvs","action":"copy","page":"总览","name":"分区","output_viewlet":"guide_pages.fvs"}},
  {"tool":"fr_set_fvs_style","arguments":{"viewlet":"guide_pages.fvs","page":"分区","widget":"标题","style":{"text":"分区销售","font_size":28,"bold":true,"color":"#F0A057"},"output_viewlet":"guide_styled.fvs"}},
  {"tool":"fr_set_fvs_layout","arguments":{"viewlet":"guide_styled.fvs","page":"分区","widget":"明细","layout":{"x":500,"y":170},"output_viewlet":"guide_final.fvs"}},
  {"tool":"fr_manage_fvs_resources","arguments":{"viewlet":"guide_final.fvs"}},
  {"tool":"fr_validate_template","arguments":{"viewlet":"guide_final.fvs"}}
]
```

预期总览页仍是“销售总览”，分区页变为“分区销售”。页面各有三个组件，两份指标配置与两份表格配置的文件名互不相同。这里的表格是静态矩阵，不是图表点击后的动态明细。

## 工具与参数

| 工具 | 支持范围 |
|---|---|
| `fr_create_blank_fvs` | `output_viewlet,width?,height?,page_name?`。默认 1920×1080，单个空白页。 |
| `fr_manage_fvs_pages` | 默认 `inspect`，也可 `add/copy/rename/delete/reorder`。`page` 可传 ID 或唯一名称，默认首页；`order` 须列出全部页面。重排跟随原当前页，禁止删除最后一页。 |
| `fr_add_fvs_widget` | `widget_type,name,content,page?,layout?,parent?`。`parent` 为已有普通组或 Tab 子页，不是 Tab 外壳。 |
| `fr_copy_fvs_widget` | `widget,name,page?,target_page?,layout?`。复制整个组件树；有层级的子件跨页请复制其父容器。 |
| `fr_delete_fvs_widget` | `widget,page?,cascade?`。返回页面、父子、事件入边、资源与图表绑定。删除容器需要 `cascade=true`，有外部入边时即使级联也拒绝。 |
| `fr_manage_fvs_groups` | `action=group` 时指定 `group` 名和至少 2 个顶层 `widgets`；`ungroup` 指定组名。只支持可证明平移的矩阵，转换相对坐标。 |
| `fr_set_fvs_layout` | `widget,layout,page?`。支持 `x,y,width,height,hide,lock,keep_ratio`。只改指定位置，不覆盖已有旋转、缩放。 |
| `fr_set_fvs_style` | `widget,style,page?`。通用 `opacity,background`；标题 `font_size,color,bold,align,text`；富文本 `text,run`；图片 `fit`。不能以纯文本覆盖公式。 |
| `fr_manage_fvs_resources` | 默认 `inspect`。`add_image` 仅接收 `image_base64`，使用返回的 `changed[0].resource`。`delete` 传 `resource`，只允许无引用的独立图像。不接收磁盘路径或 ZIP 条目。 |

### content 速查

- 标题 `title`：`{"text":"销售概览"}`。富文本 `rich_text`：`{"runs":[{"text":"本期","bold":true,"color":"#33CCAA","size":20}]}`。多段改字按实际 `run` 下标。
- 图片 `image`：`{"resource":"资源ID"}`。只新增可完整解码的单帧 PNG/JPEG/WebP，限制 12 MiB Base64 输入及 1600 万像素；`fit` 为 `stretch/auto/contain/cover`。
- 指标 `indicator`：`{"value":123,"label":"完成 ","unit":"件"}` 是静态数字卡；上例的 `data` 是独立原生 KPI2，需本地数据集、可确认的显示字段和单个度量字段。可指定 `aggregation` 为 `none/sum/count/average/min/max`。目标设计器需支持相应 FVS 插件。
- 静态表格 `table`：`{"rows":[["A","B"],["East",12]]}`。每行等宽，最多 20000 格，保存为独立 `.ec`。
- 图表 `chart`：`{"chart_type":"column","data":{"dataset":"sales","category":"area","values":["amount"]}}`，可选 `title`。新建限定 column、bar、line、area、pie、doughnut、radar；复杂图表请从已有组件复制。
- 查询输入 `query`：`{"default":"East","allow_blank":true}`；查询按钮 `query_button`：`{"text":"查询"}`。仅设置结构，不执行真实查询。
- 标签页 `tab`：`{"tabs":["概览","明细"]}`。按“组件名 · 页签名”定位子页。分组依赖既有层级需要确认时，以 ID 定位。

## 回读与复核

复制重建页面、组件、层级、模型和事件 ID，复制所需私有 `.chart/.ec/.cpt` 文件。公共图片保留共享，未触及的成员按原内容保留。源文件始终不变。含 `precomputeAttributes.json` 的大屏不会重算缓存，需在设计器检查预计算；脚本中的不透明引用不会被盲目替换。

路径冲突 `P001`、源变动 `P002`、ID 冲突 `F001`、事件或资源关系冲突 `F002`、语义/门禁/回读失败 `V001`；失败不写目标。`structure_passed=true` 与 `sql_passed=false` 或 `js_passed=false` 可同时出现，这意味着结构回读成功但不能另存。`preview=not_verified` 表示未在授权环境登录验收画面，不代表插件渲染通过。见[兼容矩阵](COMPATIBILITY_1.0.0.md)。

