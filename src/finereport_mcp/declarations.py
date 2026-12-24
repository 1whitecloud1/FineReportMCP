"""Describe the nested JSON accepted by the CPT codecs in tools/list and fr_tool_help."""
from .grid_units import ALIGN_MAP, VALIGN_MAP, PAPERS

OPS = ("set_cell", "merge", "unmerge", "set_dimensions", "set_page_layout",
       "set_chart", "insert_column", "attach_highlight", "attach_hyperlink")
STRING = {"type": "string"}
BOOL = {"type": "boolean"}


def _object(props, **kw):
    return {"type": "object", "properties": props, **kw}


def _array(item):
    return {"type": "array", "items": item}


def _alignment(values, description):
    # The implementation also accepts case-insensitive names and legacy numeric codes.
    return {"anyOf": [{"type": "string", "pattern": "^\\s*(" + "|".join(
        "".join("[" + ch + ch.upper() + "]" for ch in v) for v in values) + ")\\s*$"},
                      {"type": "integer", "enum": sorted(set(values.values()))}],
            "description": description, "examples": list(values)}


def _style(mode):
    color = {"type": ["string", "integer"], "description": "#RRGGBB 或原生整数颜色"}
    props = dict(font=STRING, size={"type": ["string", "integer"], "description": "原生整数或 15pt、16px"},
                 font_size_pt={"type": "number", "description": "磅，与 size 二选一"},
                 align=_alignment(ALIGN_MAP, "left/center/right。默认请省略，不传 default"),
                 valign=_alignment(dict(VALIGN_MAP, center=0), "top/middle/bottom，center 等同 middle"),
                 bold=BOOL, underline=BOOL, border=BOOL, fg=color, border_color=color,
                 bg={"anyOf": [color, {"type": "null"}]}, format={"type": ["string", "null"]})
    if mode != "edit":
        edge = _object(dict(style={"type": "integer", "minimum": 0, "maximum": 13}, color=color),
                       additionalProperties=False)
        props["borders"] = _object(dict.fromkeys(("top", "bottom", "left", "right"), edge),
                                   additionalProperties=False)
    if mode == "patch":
        props.update(italic=BOOL, date_format=STRING)
    return _object(props, additionalProperties=False)


def _cell(mode):
    fields = dict(coord={"type": "string", "description": "A1 或 A1:G2，也可传从零开始的 c、r"},
                  style=_style(mode), ds_col={"type": ["string", "object"], "description": "ds1.CLASSNO 或含 ds、col 的对象"},
                  mode={"enum": ["list", "group", "summary"]},
                  aggregation={"enum": ["sum", "count", "average", "min", "max"], "description": "仅用于 summary"},
                  expand={"description": "vertical/horizontal/none"}, formula=STRING,
                  diagonal_header={"type": "object", "description": "原生斜线表头，传 labels 数组，可选 backslash"})
    fields.update(dict.fromkeys(("c", "r", "cs", "rs", "style_idx", "text", "left_parent", "top_parent",
                                 "highlights", "hyperlinks", "widget"), {}))
    if mode == "build":
        fields.update(dataset=STRING, column=STRING)
    return fields


def _page():
    return dict(paper={"enum": list(PAPERS)}, orientation={"enum": ["portrait", "landscape"]},
                paper_width={}, paper_height={}, margins_mm=_object(dict.fromkeys(
                    ("top", "bottom", "left", "right"), {"type": "number"})))


def _spec():
    param = _object(dict(name=STRING, default={}), required=["name"], additionalProperties=False)
    dataset = _object(dict(name=STRING, sql=STRING, kind={"const": "sql"}, database_name=STRING,
                           params={"anyOf": [_array({"anyOf": [STRING, param]}), {"type": "null"}]},
                           allow_placeholders=BOOL), required=["name", "sql"], additionalProperties=False)
    fields = dict(datasets=_array(dataset), cells=_array(_object(_cell("build"), additionalProperties=False)),
                  page={"anyOf": [_object(_page()), {"type": "null"}]},
                  sheet_name=STRING, charts=_array({"type": "object"}), param_panel={}, header_tree={},
                  col_widths={"description": '例如 {"A":"90px"}'}, row_heights={"description": '例如 {"3":"18pt"}'})
    return _object(fields, additionalProperties=False)


def describe(name, schema):
    props = schema["properties"]
    if name in {"fr_validate_writeback_mapping","fr_validate_business_rules","fr_validate_edit_policy",
                "fr_score_writeback","fr_writeback_delivery","fr_test_template_rules",
                "fr_audit_js_dependencies","fr_set_group_validation","fr_test_writeback_transaction",
                "fr_verify_writeback_runtime","fr_set_report_validation"}:
        for key,description in {
            "catalog":"每表 connection、table、columns、primary_key，可加 schema、unique_keys、constraints。例 constraints={STATE:{type:'text',enum:['D','C'],max_length:1,source_cell:'C1'}}",
            "relations":"master 和 detail 各含 sheet、submitter、column，复合主键逐列列出",
            "rules":"每项传 name、operator、cell。写入需 message。比较用 other 格或 value 数值，条件用 when={cell,op,value}，分组用 group、limit、used、arrays",
            "states":"每项传 name、values、params、editable 或 locked、append、delete、submit。按实际业务声明不同状态",
            "cases":("按序执行，每项 action=new/edit、values、rows=[{op,values}]、expect=allow/reject" if name=="fr_test_writeback_transaction"
                     else "每项 values 为表头格值，rows 为明细格值数组，expect=allow/reject。反例传 failed_rule 名，缺格或未知公式不会判通过"),
            "readback":"按隔离连接的主键值回查。每项 submitter、where 和 expected 行数组，不传 SQL",
            "expected_source_sha256":"请用 fr_writeback_delivery 或 fr_inspect_writeback 返回的 source_sha256"
        }.items():
            if key in props:
                props[key]["description"]=description
    if "output_viewlet" in props:
        optional = "output_viewlet" not in schema.get("required", [])
        props["output_viewlet"]["description"] = "reportlets 下未占用的相对路径，禁止覆盖源文件或已有文件。" + (
            "省略时自动另存新版本。" if optional else "必填。")
    if name in ("fr_build_cpt", "fr_edit_cpt_grid", "fr_set_cell_style", "fr_set_cell_widget",
                "fr_set_widget_dictionary", "fr_set_widget_validation", "fr_create_dataset",
                "fr_update_dataset", "fr_rename_dataset", "fr_delete_dataset", "fr_copy_dataset"):
        props["dry_run"]["description"] = "true 走完整生成与校验流程，跳过发布文件，默认 false"
    if name == "fr_build_cpt":
        props["spec"] = {"anyOf": [_spec(), STRING], "description": "报表对象或等价的 JSON 对象字符串"}
    elif name == "fr_edit_cpt_grid":
        op = dict(_cell("edit"), **_page(), op={"enum": list(OPS)}, sheet=STRING, block={"type": "integer"},
                  col_widths={}, row_heights={}, freeze={}, repeat_rows={}, repeat_cols={})
        props["operations"] = {"anyOf": [_array(_object(op, required=["op"])), STRING],
                               "description": "非空操作数组或同结构 JSON 字符串。merge 用 coord 如 A1:G2"}
    elif name == "fr_set_cell_style":
        props["style"] = _style("patch")
    elif name == "fr_set_cell_widget":
        from .cell_widgets import WIDGETS
        props["widget_type"]["enum"] = [*WIDGETS, "none"]
        props["replace"]["description"] = "仅在确认移除原控件事件及字典后设为 true，类型相同可局部修改"
        props["options"]["description"] = "name、description。文本及数字用 watermark，按钮用 label，树用 leaf_only/full_path，文件用 max_files"
        props["options"]["anyOf"] = [_object(dict(name=STRING, description=STRING, label=STRING,
            watermark=STRING, leaf_only=BOOL, full_path=BOOL, max_files={"type":"integer","minimum":1,"maximum":100},
            image_types=_array({"enum":["png","jpg","jpeg","gif","bmp","webp"]}),image_preview=BOOL,
            max_size_kb={"type":"integer","minimum":1,"maximum":102400}),
            additionalProperties=False), {"type":"null"}]
    elif name == "fr_create_dataset":
        from .datasets import SUPPORTED
        props["kind"]["enum"] = [*SUPPORTED, "example"]
        props["spec"]["description"] = "新增 SQL 数据集用 sql、database_name、params。已有数据集请改用 fr_update_dataset"
    elif name == "fr_update_dataset":
        props["dataset_name"]["description"] = "必须是当前模板内已存在的准确名称，先用 fr_list_datasets 核实"
        props["changes"]["description"] = "按原类型局部修改。SQL 可传 sql、database_name、params，新增请用 fr_create_dataset 的 spec"
    elif name in ("fr_validate_writeback","fr_set_writeback"):
        props["relations"]["description"] = "每项含 master、detail，分别传 sheet、submitter、column。同表共享 cell，跨表用 master_cell，复合键逐列声明"
    elif name == "fr_tool_help":
        props["tool"]["description"] = "必填。传目标工具名，如 fr_build_cpt"
        props["arguments"]["description"] = "可选。传目标工具的完整参数对象，外层仍须提供 tool"
    elif name == "fr_db_probe":
        props["action"]["description"] = "tables/columns/indexes/relations/profile。查去重值用 fr_db_distinct(table,column)"
    elif name == "fr_db_dry_run":
        props["sql"]["description"] = "单条只读查询。先查 fr_schema_columns，检验子查询输出及一对多汇总粒度"
        props["limit"]["description"] = "返回 1 到 50 行，默认 20，超出范围自动截断"
