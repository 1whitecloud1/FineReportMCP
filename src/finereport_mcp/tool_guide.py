"""Discover registered MCP tools and validate proposed calls without invoking them."""
from __future__ import annotations

from copy import deepcopy
from difflib import get_close_matches
import re

from jsonschema import Draft202012Validator

from .db_probe import DBX_HINT, DBX_SOURCES, check_columns, check_distinct, check_probe
from .input_checks import InputIssue
from .validators.query_review import review_query
from .declarations import describe, OPS
from .config import Settings, resolve_viewlet_path
from .storage import bounded_json
from .validators.native_sql import case_review, missing_reason
from .validators.sql_validator import simple_sql_issue

SQL_GUIDANCE = (
    "帆软原生功能优先。写 SQL 前先判断能否用分组、横纵扩展、父子格、数据字典、条件属性和公式完成。"
    "SQL 主要负责取数、关联、过滤及必要的业务计算。先用 fr_validate_sql_simplicity 检查拟写的查询。"
    "逐项看 joins。仅显示名称先验证键唯一、空值与缺失匹配，CPT 优先数据字典。主从展示优先分数据集、父子格、扩展和数据列过滤。"
    "FVS 优先复用同粒度数据集和原生联动。保留影响权限、过滤、分组或跨表计算的 JOIN，说明用途。避免逐行查库、重复汇总。"
    "确需保留 CASE WHEN 或 CASE 值 WHEN 时，每个 CASE 后紧跟具体业务理由，例如 "
    "CASE /* 保留理由：统一跨报表地区分组键，避免空地区拆成多组 */ WHEN ... END。"
    "交付时向用户逐项说明保留理由和改用原生功能的影响，不能用注释豁免写死交叉表列。"
    "AI 新写或改写数据集必须使用满足需求的最简单 SQL，优先复用原查询，只取必要字段。"
    "SQL 必须合理换行，方便用户在设计器阅读。SELECT、FROM、各 JOIN、WHERE、GROUP BY、HAVING、ORDER BY 分行，"
    "长字段列表每行一个字段，复杂计算和 CASE 分层缩进，筛选条件及可选联动条件逐行对齐。"
    "使用真实换行，严禁在字符串、带引号标识符或帆软 ${...} 表达式内部断行。"
    "能用帆软分组、父子格、横纵扩展和汇总完成的展示，禁止用成排 CASE WHEN 写死列。"
    "参数联动优先用控件字典和简短条件，多选用受限值域的 IN，禁止堆叠 CAST、COALESCE、LOCATE 做匹配。"
    "保留必要的业务计算、权限过滤和安全绑定，禁止拼接自由文本或绕过检查直接写模板。"
)
SQL_WRITERS = {
    "fr_build_cpt", "fr_create_cpt_from_sql", "fr_patch_dataset_sql",
    "fr_create_dataset", "fr_update_dataset", "fr_apply_changeset",
    "fr_build_fvs", "fr_edit_fvs",
}

EXAMPLES = {
    "fr_set_cell_style": {"viewlet": "example.cpt", "coord": "A1", "style": {"valign": "middle"}, "dry_run": True},
    "fr_convert_units": {"value":15,"unit":"pt"},
    "fr_check_pagination": {"viewlet":"example.cpt","column_counts":{"C":5},"row_counts":{"4":9},
                            "require_single_width":True},
    "fr_check_crosstab": {"viewlet":"example.cpt","row_cells":["A4","B4"],"column_cell":"C3","value_cell":"C4"},
    "fr_compare_layout": {"viewlet":"example.cpt","reference_viewlet":"demo/NewbieGuide/交叉报表.cpt"},
    "fr_edit_cpt_grid": {"viewlet":"example.cpt","output_viewlet":"example-layout.cpt","operations":[
        {"op":"set_cell","coord":"A1","style":{"font_size_pt":15,"bold":True}},
        {"op":"set_cell","coord":"A3","diagonal_header":{"labels":["列","行"]}},
        {"op":"set_dimensions","col_widths":{"A":"90px"},"row_heights":{"3":"18pt"}},
        {"op":"set_page_layout","paper":"A4","orientation":"landscape","margins_mm":{"left":8,"right":8}}]},
    "fr_validate_param_linkage": {"viewlet": "example.cpt", "parent": "classno", "child": "studentno"},
    "fr_check_param_expressions": {"viewlet":"example.cpt"},
    "fr_check_dictionary_quality": {"viewlet":"example.cpt","widget":"sku_ids","params":{"cat_id":6}},
    "fr_audit_precision": {"viewlet":"example.cpt","keys":["订单ID","产品ID"]},
    "fr_reconcile_reports": {"viewlet":"B.cpt","reference_viewlet":"A.cpt","keys":["d.订单ID","产品ID"],
                             "reference_keys":["订单ID","产品ID"]},
    "fr_set_production_pagination": {"viewlet":"example.cpt","fixed_rows":30,"horizontal_center":True},
    "fr_set_cell_event":{"viewlet":"events.cpt","coord":"B2","event":"stopedit","js":"var value=this.getValue();","dry_run":True},
    "fr_inspect_form_behavior":{"viewlet":"expense.cpt"},
    "fr_configure_form_behavior":{"viewlet":"events.cpt","output_viewlet":"adjusted.cpt","behavior":{"insert_policies":{"B2":"empty"},"hide_columns":["R"]},"dry_run":True},
    "fr_replay_form":{"viewlet":"expense.cpt","cases":[{"name":"travel","values":{"A1":"D"},"rows":[{"B6":"travel","C6":40}],"expect":"allow","outputs":{"D6":[80]}}]},
    "fr_audit_datasource_sql":{"viewlet":"expense.cpt","targets":{"LAB":"oracle19c"}},
    "fr_generate_acceptance_cases":{"plan":{"base":{"today":"2026-01-05","values":{"A1":"D"},"rows":[{"A2":"A","C2":4},{"A2":"B","C2":5}]},"detail_fields":["A2","C2"],"rules":[{"name":"required","operator":"not_empty","cell":"A1"}]}},
    "fr_score_acceptance":{"viewlet":"expense.cpt","profile_id":"Travel-01"},
    "fr_build_writeback":{"viewlet":"grid.cpt","output_viewlet":"reviewed.cpt","form":{"toolbar":{"verify":True,"submit":True},"row_buttons":[{"coord":"C2","target":"A2","action":"append"}]}},
    "fr_validate_business_rules":{"viewlet":"example.cpt","rules":[{"name":"limit","cell":"H6","operator":"<=","other":"G6"}]},
    "fr_validate_edit_policy":{"viewlet":"example.cpt","states":[{"name":"confirmed","values":{"A1":"C"},"locked":["B1"],"append":False,"delete":False,"submit":False}]},
    "fr_test_template_rules":{"viewlet":"example.cpt","cases":[{"name":"too_many","rows":[{"G6":3,"H6":4}],"expect":"reject","failed_rule":"limit"}]},
    "fr_simulate_writeback":{"viewlet":"example.cpt","snapshot":{"lines":{"L11":{"price":"12.345","ordered":100,"other":75}}},"cases":[{"action":"new","id":"Q1","operations":[{"op":"add","values":{"line":"L11","lot":"A","qty":26,"reject":0}}],"expect":"reject"}]},
    "fr_version_cpt":{"viewlet":"example.cpt","action":"replace","candidate":"review.cpt","dry_run":True},
    "fr_set_writeback_page": {"viewlet":"example.cpt","unload_check":True,"toolbar":{"append":True,"delete":True}},
    "fr_test_param_scenarios": {"viewlet": "example.cpt", "parent": "classno", "child": "studentno", "dataset": "ds1"},
    "fr_validate_sql_simplicity": {"sql": "SELECT\n    CLASSNO,\n    STUDENTNO,\n    NAME,\n    COURSE,\n    GRADE\nFROM STSCORE\nWHERE CLASSNO='${classno}'"},
    "fr_validate_grid_logic": {"viewlet": "example.cpt"},
    "fr_validate_requirements": {"viewlet": "example.cpt", "required_columns": ["ds1.STUDENTNO", "ds1.NAME"],
                                 "required_headers": ["学号", "姓名"], "required_widgets": ["classno", "studentno"]},
    "fr_preview_verify": {"viewlet": "example.cpt", "params": {"classno": "Class1"}, "expected_headers": ["姓名"]},
    "fr_schema_columns": {"table": "STSCORE"},
    "fr_db_distinct": {"table": "STSCORE", "column": "CLASSNO", "limit": 20},
    "fr_db_probe": {"action": "columns", "table": "STSCORE"},
    "fr_db_dry_run": {"sql": "SELECT DISTINCT CLASSNO\nFROM STSCORE\nORDER BY CLASSNO", "limit": 10},
    "fr_search_templates": {"query": "应收应付", "ext": "cpt"},
    "fr_inspect_template": {"viewlet": "GettingStarted.cpt"},
    "fr_inspect_grid": {"viewlet": "GettingStarted.cpt", "row_end": 10},
    "fr_inspect_fvs": {"viewlet": "demo/example.fvs"},
    "fr_build_cpt": {"output_viewlet": "exercises/example.cpt", "spec": {
        "datasets": [{"name": "ds1", "database_name": "FRDemo", "params": ["banji"],
                      "sql": "SELECT CLASSNO\nFROM STSCORE\nWHERE CLASSNO='${banji}'"}],
        "cells": [{"coord": "A1", "text": "班级", "style": {"bold": True, "border_color": "#7F9DB9"}},
                  {"coord": "A2", "ds_col": "ds1.CLASSNO", "mode": "group", "expand": "vertical"}]}},
    "fr_search_docs": {"query": "下拉复选框 参数联动"},
    "fr_tool_help": {"tool": "fr_build_cpt"},
}
# Populated from the FastMCP Tool objects at registration, not a second schema list.
CATALOG = {}
BASE = {}


def remember(tool):
    BASE[tool.name] = Draft202012Validator(deepcopy(tool.parameters))
    describe(tool.name, tool.parameters)
    CATALOG[tool.name] = (tool.description, Draft202012Validator(tool.parameters))


def _field_names(keys):
    # Never include unknown values, SQL, filesystem paths or unrestricted user strings.
    return "、".join(sorted(k if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,39}", k)
                           else "未声明字段" for k in keys)[:8])


def _types(prop):
    return {v.get("type", "JSON") for v in prop.get("anyOf", [prop])}


def _dbx_request(data):
    return str(data.get("source", "")).lower().strip() in DBX_SOURCES


def _connection(data):
    """Use an existing CPT dataset's own connection if an update inherits it."""
    viewlet = data.get("viewlet")
    if not viewlet or not viewlet.lower().endswith(".cpt"):
        return None
    try:
        from .cpt_changes import source
        root = source(viewlet)[3]
        return next((t.findtext("Connection/DatabaseName") for t in root.findall("TableDataMap/TableData")
                     if t.get("name") == data.get("dataset_name")), None)
    except (ValueError, OSError, SyntaxError):
        return None


def _submitted_sql(name, data):
    """Only inspect SQL supplied for writing, never inherited queries or embedded data."""
    if name == "fr_create_cpt_from_sql":
        yield "sql", data.get("sql"), data.get("database_name", "FRDemo")
    elif name == "fr_patch_dataset_sql":
        yield "new_sql", data.get("new_sql"), data.get("database_name") or _connection(data)
    elif name in ("fr_create_dataset", "fr_update_dataset"):
        key = "spec" if name == "fr_create_dataset" else "changes"
        if isinstance(data.get(key), dict):
            yield key + ".sql", data[key].get("sql"), data[key].get("database_name") or ("FRDemo" if key == "spec" else _connection(data))
    elif name == "fr_build_cpt":
        spec = data["spec"]
        if isinstance(spec, dict) and isinstance(spec.get("datasets"), list):
            for i, ds in enumerate(spec["datasets"]):
                if isinstance(ds, dict):
                    yield f"spec.datasets[{i}].sql", ds.get("sql"), ds.get("database_name", "FRDemo")
    elif name in ("fr_build_fvs", "fr_edit_fvs"):
        ops = data.get("operations")
        if isinstance(ops, str):
            try:
                ops = bounded_json(ops)
            except (ValueError, RecursionError):
                raise InputIssue("operations 请传数组或合法的 JSON 数组字符串") from None
        if isinstance(ops, list):
            for i, op in enumerate(ops):
                if isinstance(op, dict) and op.get("op") == "set_dataset":
                    yield f"operations[{i}].sql", op.get("sql"), op.get("database_name")
    elif name == "fr_apply_changeset":
        for i, step in enumerate(data["steps"]):
            if step.get("tool") in ("fr_create_dataset", "fr_update_dataset") and isinstance(step.get("args"), dict):
                for path, sql, db in _submitted_sql(step["tool"], dict(step["args"], viewlet=data.get("viewlet"))):
                    yield f"steps[{i}].args.{path}", sql, db


def _hint(name, data):
    if name in {"fr_set_cell_widget","fr_set_widget_dictionary","fr_set_widget_validation","fr_inspect_cell_properties"}:
        return "请核对 sheet、block、coord 与已有控件类型。用 fr_inspect_grid 确定合并区域左上角"
    if name in DATASET_TRIALS:
        return "请用 fr_list_datasets 确认源版本和名称，fr_inspect_dataset 核对数据集类型及绑定字段"
    if name in ("fr_db_probe", "fr_schema_columns", "fr_db_distinct", "fr_db_dry_run"):
        if _dbx_request(data):
            return DBX_HINT
        if data.get("action") == "distinct" or name == "fr_db_distinct":
            return '本地去重改用 fr_db_distinct，参数 {"table":"STSCORE","column":"CLASSNO"}，不传 type 或 action'
        if name == "fr_db_probe":
            return "查列可用 fr_schema_columns。fr_db_probe 的 action 可选 tables、columns、indexes、relations、profile"
    if name == "fr_build_cpt":
        return "请核对 spec.datasets[].params 参数数组及 spec.cells[].coord、ds_col、style"
    if name == "fr_tool_help":
        args = data.get("arguments")
        if isinstance(args, dict) and "spec" in args and "output_viewlet" in args:
            return '把原参数放在 arguments，外层补上 "tool":"fr_build_cpt"'
        return '例如 {"tool":"fr_set_cell_style"}。预检时再加 arguments'
    if name == "fr_set_cell_style":
        return "核对 coord、sheet 和 style，align 用 left/center/right，valign 用 top/middle/bottom"
    if name == "fr_edit_cpt_grid":
        return "请核对 operations[].op、coord、sheet 与源模板结构，可先 dry_run=true"
    if name == "fr_db_dry_run":
        return "请传单条只读 SELECT 或 WITH，检查 params 和 dialect，外部数据库需配置只读连接"
    return "请核对参数类型和字段名"


def _target_issue(name, data, schema):
    key = "target_viewlet" if name == "fr_clone_template" else "output_viewlet"
    dest = data.get(key)
    if dest is None:
        return None
    advice = "请改用未占用的新路径"
    if key not in schema.get("required", []):
        advice += "，或省略 output_viewlet 自动另存新版本"
    source = data.get("viewlet") or data.get("source_viewlet")
    cfg = Settings.load()
    try:
        if cfg.reportlets_dir:
            dst = resolve_viewlet_path(dest, cfg)
            if source and dst == resolve_viewlet_path(source, cfg):
                return f"P001 {key} 与源模板相同，拒绝覆盖。{advice}"
            if dst.exists():
                return f"P001 {key} 目标已存在，拒绝覆盖。{advice}"
        elif source and source.replace(chr(92), "/").casefold() == dest.replace(chr(92), "/").casefold():
            return f"P001 {key} 与源模板相同，拒绝覆盖。{advice}"
    except (OSError, ValueError):
        return f"P001 请检查源文件与 {key}，使用 reportlets 下的相对路径及合法扩展名"
    return None


def _nested_error(error):
    while error.context:
        error = max(error.context, key=lambda e: (len(e.absolute_path), e.validator != "type"))
    path = "".join(f"[{k}]" if isinstance(k, int) else "." + _field_names([k]) for k in error.absolute_path)
    if error.validator == "additionalProperties":
        allowed = error.schema.get("properties", {})
        return f"{path[1:]} 存在未声明字段，可用 " + "、".join(allowed)
    if error.validator == "enum":
        return f"{path[1:]} 可选 " + "、".join(map(str, error.validator_value))
    if error.validator == "type":
        return f"{path[1:]} 需要 {error.validator_value}"
    return f"{path[1:]} 与字段声明不符，请核对类型和可选值"


def diagnose(name, data, *, preflight=False, checks=None):
    """Shared validation for help and invocation. Never run a submitted query or publish files."""
    _, validator = CATALOG[name]
    schema = validator.schema
    props = schema["properties"]
    if not isinstance(data, dict):
        return "参数需要 JSON 对象"
    problems = []
    missing = set(schema.get("required", [])) - data.keys()
    extra = data.keys() - props.keys()
    if missing:
        problems.append("缺少必填字段 " + _field_names(missing))
    if extra:
        problems.append("未声明字段 " + _field_names(extra))
    for key in props:
        if key not in data:
            continue
        value = data[key]
        types = _types(props[key])
        # JSON Schema accepts integral floats. Do not coerce flags or counters.
        if (value is not None and "integer" in types and not types.intersection({"number", "string"})
                and type(value) is not int):
            problems.append(f"{key} 需要 integer 整数")
        elif value is not None and "boolean" in types and types <= {"boolean", "null"} and type(value) is not bool:
            problems.append(f"{key} 需要 boolean 布尔值")
    if not problems:
        error = next(BASE[name].iter_errors(data), None)
        if error is not None:
            key = next(iter(error.path), None)
            if key in props:
                problems.append(f"{key} 需要 " + "/".join(sorted(_types(props[key]))))
            else:
                problems.append("输入结构与工具声明不符")
    if problems:
        return "。".join(problems[:4] + ["允许字段 " + "、".join(props), _hint(name, data)])
    try:
        if name == "fr_convert_units":
            from .grid_units import fr_convert_units
            fr_convert_units(**data)
        if name == "fr_check_pagination":
            from .pagination import counts
            counts(data.get("column_counts"), True)
            counts(data.get("row_counts"), False)
        if name == "fr_check_param_expressions" and bool(data.get("viewlet")) == bool(data.get("sql")):
            return "请只传 viewlet 或非空 sql"
        if name in ("fr_check_dictionary_quality","fr_audit_precision","fr_reconcile_reports"):
            from .production_audit import _columns, _options
            _options(data.get("params"),data.get("limit",10),data.get("scale",2))
            if name=="fr_reconcile_reports":
                _columns(data["keys"])
                if data.get("reference_keys") is not None:
                    _columns(data["reference_keys"])
                    if len(data["reference_keys"])!=len(data["keys"]):
                        return "两侧业务键必须逐列对应"
        if name=="fr_set_production_pagination" and data.get("fixed_rows") is not None and not 0<=data["fixed_rows"]<=500:
            return "fixed_rows 应为 0–500 的整数，0 关闭固定行数"
        if name == "fr_compare_layout" and not (0 <= data.get("tolerance_pct",10) <= 100 and 1 <= data.get("limit",80) <= 300):
            return "tolerance_pct 范围 0–100，limit 范围 1–300"
        if name == "fr_check_crosstab":
            coords = [s.strip().upper() for s in [*data["row_cells"], data["column_cell"], data["value_cell"]]]
            if (not 3 <= len(coords) <= 14 or len(set(coords)) != len(coords) or
                    any(not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,5}", addr) for addr in coords)):
                return "row_cells 用 1 至 12 个行维度坐标，另传 column_cell、value_cell。坐标如 A4，不可重复"
            if data.get("expected_aggregation","sum") not in ("sum","average","min","max","count"):
                return "expected_aggregation 支持 sum、average、min、max、count"
        if name == "fr_edit_cpt_grid":
            from .grid_engine import check_layout_op, coord_hint
            ops = data["operations"]
            if isinstance(ops,str):
                try:
                    ops = bounded_json(ops)
                except (ValueError, RecursionError):
                    return "operations 请传数组或合法的 JSON 数组字符串"
            if not isinstance(ops,list) or not ops:
                return "operations 应为非空操作数组"
            data = dict(data, operations=ops)
            for i, op in enumerate(ops):
                if not isinstance(op,dict) or not isinstance(op.get("op"), str):
                    return f"operations[{i}] 需要带 op 的对象"
                if op["op"] not in OPS:
                    return f"operations[{i}].op 可选 " + "、".join(OPS)
                try:
                    check_layout_op(op, preflight=True)
                except InputIssue as exc:
                    return f"operations[{i}].{exc}" + coord_hint(op)
        if name == "fr_set_cell_style":
            from .cells import validate_style
            from .grid_engine import coord_hint, parse_a1
            try:
                parse_a1(data["coord"])
            except (ValueError, TypeError):
                return "coord 应为单个单元格坐标，如 A1"
            try:
                validate_style(data["style"])
            except InputIssue as exc:
                return str(exc) + coord_hint(data)
            except (ValueError, TypeError, AttributeError):
                return "style 请检查字体、颜色、格式及单边边框" + coord_hint(data)
        if name in ("fr_validate_param_linkage", "fr_test_param_scenarios"):
            parent, child = data.get("parent"), data.get("child")
            if (parent is None) != (child is None) or parent is not None and (not parent or not child or parent == child):
                return "parent 和 child 需同时传入两个不同的控件名，或同时省略"
            if not 2 <= data.get("max_parents", 10) <= 30:
                return "max_parents 应为 2 到 30 的整数"
            if data.get("submit_mode", "any") not in ("any", "manual", "auto"):
                return "submit_mode 可选 any、manual、auto"
        if name == "fr_validate_sql_simplicity":
            items = [data[k] for k in ("sql", "viewlet") if data.get(k) is not None]
            if len(items) != 1 or not items[0].strip():
                return "只传一项非空 sql 或 viewlet"
        if name == "fr_validate_requirements":
            if not any(data.get(k) for k in ("required_headers","required_columns","required_widgets","required_groups")):
                return "至少提供 required_headers、required_columns、required_widgets 或 required_groups 之一"
            if any(v not in ("vertical","horizontal") for v in (data.get("required_groups") or {}).values()):
                return "required_groups 的值应为 vertical 或 horizontal"
        if name == "fr_preview_verify" and (not 1 <= data.get("timeout_sec", 15) <= 60 or
                data.get("expected_rows") is not None and data["expected_rows"] < 1):
            return "expected_rows 为包含表头的正整数，timeout_sec 范围为 1 到 60 秒"
        if name == "fr_db_probe":
            check_probe(**data)
        elif name == "fr_db_distinct":
            check_distinct(**data)
        elif name == "fr_schema_columns":
            check_columns(**data)
            if preflight and _dbx_request(data):
                return DBX_HINT
        elif name == 'fr_build_form':
            if (data.get('viewlet') is None)==(data.get('spec') is None):
                return 'viewlet 和 spec 只能指定一项'
            if data.get('spec') is not None:
                issue=diagnose('fr_build_cpt',dict(output_viewlet=data['output_viewlet'],spec=data['spec']),preflight=preflight,checks=checks)
                if issue:
                    return issue
        elif name == 'fr_run_tool':
            target=data['tool'].strip().removeprefix('mcp__finereport__')
            if target not in CATALOG or target=='fr_run_tool':
                return '只能指定已注册工具，不得嵌套 fr_run_tool'
            return diagnose(target,data['arguments'],preflight=preflight,checks=checks)
        elif name == "fr_build_cpt":
            spec = data["spec"]
            if isinstance(spec, str):
                try:
                    spec = bounded_json(spec)
                except (TypeError, ValueError, RecursionError):
                    return "spec 请传 JSON 对象或合法的 JSON 对象字符串"
            from .grid_engine import check_build_shape
            check_build_shape(spec)
            if not data["output_viewlet"].lower().endswith(".cpt"):
                return "output_viewlet 应为以 .cpt 结尾的相对路径"
            data = dict(data, spec=spec)
        if name == "fr_audit_datasource_sql":
            from .datasource_audit import target
            if (data.get('viewlet') is None)==(data.get('sql') is None):
                return 'viewlet 和 sql 二选一'
            if not 1<=len(data.get('targets',{}))<=128 or data.get('sql') is not None and set(data['targets'])!={'*'}:
                return 'targets 按连接名提供版本。直接传 sql 时用 {"*":"dm8:oracle"}'
            try:
                for version in data['targets'].values():
                    target(version)
            except ValueError as e:
                return str(e)
        if name == "fr_db_dry_run":
            from .domestic_sql import profile
            if profile(data.get('dialect','sqlite')):
                return 'D003 国产库未绑定专用驱动，请用 fr_audit_datasource_sql 按产品版本与兼容模式静态检查，未执行 SQL'
            from .db_probe import prepare_dry_sql, check_dry_plan
            sql = data["sql"]
            cleaned = prepare_dry_sql(sql, data.get("params"))
            local = data.get("dialect", "sqlite").strip().lower() == "sqlite"
            code, detail = review_query(sql, local=local)
            if checks is not None:
                checks["sql"] = code or detail
            if code:
                return f"{code} sql，{detail}"
            if preflight and local and "${" not in cleaned:
                check_dry_plan(cleaned, data.get("limit", 20))
            if not local and not Settings.load().readonly_dsn:
                return "D003 外部方言试跑需配置 FR_READONLY_DSN，未连接外部数据库"
        if name in SQL_WRITERS:
            for path, sql, db in _submitted_sql(name, data):
                if isinstance(sql, str) and (issue := simple_sql_issue(sql)):
                    return f"字段 {path} 的查询过于复杂。{issue}"
                if isinstance(sql, str) and "${" in sql:
                    from .param_scenarios import expressions
                    check = expressions({"candidate":sql})
                    if check["fail_count"]:
                        return f"字段 {path} 存在参数表达式风险。请用 fr_check_param_expressions 检查。" + next(
                            (i["detail"] for i in check["issues"] if i["level"]=="FAIL"),"请核对占位符")
                if isinstance(sql, str):
                    for finding in case_review(sql):
                        if not finding["reason_provided"]:
                            fvs = name in ('fr_build_fvs','fr_edit_fvs') or str(data.get('viewlet','')).lower().endswith('.fvs')
                            return f"字段 {path}，" + missing_reason(finding, fvs=fvs)
                    code, detail = review_query(sql, local=str(db).strip().casefold() == "frdemo")
                    if checks is not None:
                        checks[path] = code or detail
                    if code:
                        return f"{code} {path}，{detail}"
        error = next(validator.iter_errors(data), None)
        if error is not None:
            return _nested_error(error)
        if issue := _target_issue(name, data, schema):
            return issue
        if preflight and name == "fr_patch_dataset_sql" and data["viewlet"].lower().endswith(".cpt"):
            from .datasets import Template, _column_sites
            from .column_refs import validate_projection
            from .sql_layout import format_dataset_sql
            try:
                doc = Template(data["viewlet"])
            except (OSError, ValueError, SyntaxError):
                return "P001 请核对源模板路径和格式"
            node = doc.get(data["dataset_name"]).find("Query")
            if node is None:
                return "该数据集没有 Query，请先用 fr_inspect_dataset 核对类型"
            sites = _column_sites(doc)
            node.text = format_dataset_sql(data["new_sql"]) if data.get("sql_mode", "dataset") == "dataset" else data["new_sql"]
            validate_projection(doc.root, data["dataset_name"], sites)
        if name in ("fr_edit_cpt_grid", "fr_set_cell_style"):
            cfg = Settings.load()
            if cfg.reportlets_dir:
                try:
                    source = resolve_viewlet_path(data["viewlet"], cfg, must_exist=True)
                except (FileNotFoundError, OSError, ValueError):
                    return "P001 viewlet 源模板不存在或相对路径无效，请用 fr_search_templates 核对文件及扩展名"
                if source.suffix.lower() != ".cpt" or not (data.get("output_viewlet") or ".cpt").lower().endswith(".cpt"):
                    return "P001 viewlet 和 output_viewlet 须为 .cpt 模板"
        viewlet = data.get("viewlet")
        if isinstance(viewlet, str):
            if "fvs" in name and viewlet.lower().endswith(".cpt"):
                return "当前是 CPT 模板，使用 fr_inspect_template 或 fr_inspect_grid"
            if name in ("fr_inspect_grid", "fr_edit_cpt_grid") and viewlet.lower().endswith(".fvs"):
                return "当前是 FVS 看板，使用 fr_inspect_fvs 或 fr_edit_fvs"
    except InputIssue as exc:
        return str(exc)
    except (TypeError, KeyError, ValueError, RecursionError, OverflowError):
        return _hint(name, data)
    return None


def _suggest(name):
    return get_close_matches(name[:100], CATALOG, n=4, cutoff=0.55)


def error_message(name, reason):
    if reason.startswith(("P001 ", "S17 ", "S18 ", "D003 ", "W001 ", "D002 ")):
        code, detail = reason.split(" ", 1)
        return f"{code} {name}，{detail}"
    return f'V001 unexpected input: {name}，{reason}。可调用 fr_tool_help({{"tool":"{name}"}}) 查看声明'


DATASET_TRIALS = {"fr_create_dataset", "fr_update_dataset", "fr_delete_dataset", "fr_rename_dataset",
                  "fr_copy_dataset"}
WRITEBACK_TRIALS = {"fr_configure_form_behavior","fr_set_group_validation", "fr_set_writeback", "fr_manage_writeback_fields", "fr_set_writeback_keys",
                    "fr_set_writeback_type", "fr_set_report_validation", "fr_manage_submit_events",
                    "fr_set_writeback_page", "fr_set_production_pagination", "fr_build_writeback", "fr_set_cell_event", "fr_version_cpt"}
TRIALS = DATASET_TRIALS | WRITEBACK_TRIALS | {
    "fr_build_dashboard", "fr_build_form", "fr_build_cpt", "fr_edit_cpt_grid", "fr_set_cell_style", "fr_set_cell_widget",
    "fr_set_widget_dictionary", "fr_set_widget_validation", "fr_inspect_cell_properties",
    "fr_validate_writeback", "fr_inspect_dataset",
}


def _trial(name, arguments, result):
    """Explicit allowlist. Never forward user flags that would publish or probe."""
    from . import server, cells, cell_widgets, datasets, writeback_tools, production_pages, workflows
    try:
        if name == "fr_inspect_cell_properties":
            info = cells.fr_inspect_cell_properties(**arguments)
            result["location"] = {k: info[k] for k in ("requested_coord", "anchor_coord", "merged_range")}
            return None
        if name == "fr_inspect_dataset":
            datasets.Template(arguments["viewlet"]).get(arguments["dataset_name"])
            result["scope"] = "已核实模板中的数据集名称，未执行列探查或查询"
            return None
        if name == "fr_create_dataset" and arguments["kind"] == "example":
            datasets.Template(arguments["viewlet"]).available(arguments["dataset_name"])
            result["scope"] = "仅核实声明与数据集名称是否可用，未读取样本数据"
            return None
        if name == "fr_validate_writeback":
            outcome = writeback_tools.fr_validate_writeback(**arguments)
        else:
            module = next(m for m in (server, cells, cell_widgets, datasets, writeback_tools, production_pages, workflows)
                          if hasattr(m, name))
            outcome = getattr(module, name)(**dict(arguments, dry_run=True))
        findings = [v for v in outcome.get("warnings", []) if isinstance(v,str) and
                    re.match(r"^W10[1-7] ",v)]
        if findings:
            result["warnings"] = findings[:20]
    except InputIssue as exc:
        return str(exc)
    except FileNotFoundError:
        return "P001 文件不存在，请用 fr_search_templates 核对源路径及扩展名"
    except (FileExistsError, OSError):
        return "P001 请核对源模板、目标是否已被占用以及目录权限"
    except SyntaxError:
        return "V001 源模板结构无法读取，请核对 XML 与文件类型"
    except (TypeError, KeyError, IndexError, AttributeError, ValueError, OverflowError, RecursionError):
        return _hint(name, arguments)
    if outcome.get("ok"):
        return None
    if outcome.get("blocked_by_dependencies"):
        return "dataset_name 存在引用或依赖无法确定，先用 fr_check_dataset_dependencies 核对"
    if outcome.get("code") == "P002":
        return "P002 源版本已变化，请重新检查模板版本和 expected_source_sha256"
    if name in ('fr_build_dashboard','fr_build_form'):
        return str(outcome.get('error','批量构建预检未通过'))[:320]
    if name in ("fr_build_writeback","fr_set_cell_event","fr_version_cpt","fr_configure_form_behavior","fr_set_group_validation"):
        return str(outcome.get("error","填报预检未通过"))[:320]
    if name in WRITEBACK_TRIALS or name == "fr_validate_writeback":
        for risk in outcome.get("business_risks",[]):
            if risk["level"]=="FAIL":
                return "{code} {location} {reason}。{fix}".format(**risk)
        report = outcome.get("writeback", outcome)
        messages = [*report.get("issues", []), *(i for s in report.get("sheets", []) for i in s.get("issues", []))]
        if any(str(message).startswith("W107 ") for message in messages + list(report.get("warnings", []))):
            return "W107 当前模板没有填报提交器，请用 fr_set_writeback 配置后复验"
        for token, hint in (("复合键", "relations 需要逐列声明主表复合键"),
                            ("主键格", "同表明细必须引用相同的主键格或参数"),
                            ("提交器排在", "请检查提交顺序，新增先单头，删除先明细"),
                            ("匹配键", "keys 需要匹配 catalog 中完整的主键或唯一键"),
                            ("目标字段", "fields 中存在 catalog 未声明的列"),
                            ("单元格", "fields 引用不存在或不唯一的单元格"),
                            ("连接", "请核对 catalog 连接、表和主明细关系")):
            if any(token in str(i) for i in messages):
                return "W001 " + hint
        return "填报或页面预检未通过，请核对工作表、字段配置与声明，查看对应工具的详细校验结果"
    if outcome.get("blocked_by_gate"):
        issues = outcome.get("gate", {}).get("issues", [])
        codes = [i["code"] for i in issues if i.get("level") == "FAIL" and re.fullmatch(r"[A-Z]\d{1,4}", str(i.get("code")))]
        return "spec.datasets SQL 门禁未通过 " + "、".join(codes) + "，请用 dry_run=true 查看失败项"
    if outcome.get("blocked_by_semantics"):
        return "模板语义检查未通过，请用 dry_run=true 检查单元格重叠、父格与绑定"
    return "模板试跑被阻止，请用 dry_run=true 查看检查结果"


EXAMPLES.update({
    'fr_find_examples':dict(requirement='车间设备时长，条形图联动明细表',ext='fvs'),
    'fr_learn_example':dict(viewlet='demo/analytics/产品营收分析.fvs'),
    'fr_plan_transfer':dict(viewlet='work/设备.fvs',requirement='条形图联动明细表',dataset='ds_device',
                            dimensions=['车间'],measures=['检修分钟'],parameters={'area':'车间'}),
    'fr_plan_task':dict(requirement='大屏验收',viewlet='work/设备.fvs'),
    'fr_accept':dict(viewlet='work/设备.fvs',runtime=False),
    'fr_next_step':{},
    'fr_run_tool':dict(tool='fr_list_datasets',arguments=dict(viewlet='work/设备.fvs')),
    'fr_diagnose':dict(viewlet='work/设备.fvs'),
    'fr_build_dashboard':dict(output_viewlet='work/能耗.fvs',spec=dict(dataset='energy',category='部门',value='用量',parameter='dept',default='甲',
        datasets=[dict(name='energy',kind='embedded',spec=dict(columns=['部门',dict(name='用量',type='int')],rows=[['甲',28],['乙',17]]))]),dry_run=True),
    'fr_build_form':dict(output_viewlet='work/填报.cpt',spec=dict(cells=[dict(coord='A1',text='备注'),dict(coord='B1',text='')]),
                         form=dict(widgets=[dict(coord='B1',widget_type='textarea')]),dry_run=True),
    'fr_check_fvs_consistency':dict(viewlet='work/设备.fvs',rules=[dict(kind='capacity',dataset='用能',by=['部门'],value='用量',target='@预算',limit='额度'),dict(kind='aggregate',dataset='用能',target='总量',value='用量')],reference={'预算':dict(columns=['部门','额度'],rows=[['A',15]])}),
    'fr_fit_fvs_table':dict(viewlet='work/设备.fvs',widget='明细',page_rows=5,dry_run=True),
    'fr_import_fvs_snapshots':dict(viewlet='work/设备.fvs',files=[dict(dataset='用能',file_path='energy.csv',keys=['部门'],options=dict(types={'用量':'int'}))],dry_run=True),
    'fr_audit_fvs_business':dict(viewlet='work/设备.fvs',datasets={'用能':{'columns':['设备','用量'],'rows':[['A',12],['B',17]]}}),
    'fr_test_fvs_interactions':dict(viewlet='work/设备.fvs',run_browser=False,max_steps=60,timeout_seconds=65),
    'fr_review_visual':dict(viewlet='work/设备.fvs',capture=False),
    'fr_score_transfer':dict(viewlet='work/设备.fvs',profile_id='review_01',runtime=False),
})


def fr_tool_help(tool: str, arguments: dict | None = None) -> dict:
    """查真实工具名、说明、参数 Schema 和常用示例。tool 传 fr_ 名称或关键词。可选 arguments 预检参数、输出冲突及可解析 SQL，可读取本地字段元数据。支持试跑的 CPT 操作会在内存验证。不会执行用户查询或写文件。"""
    name = tool.strip().removeprefix("mcp__finereport__")
    if not name or len(name) > 150:
        raise InputIssue("tool 需要工具名或短关键词")
    if name not in CATALOG:
        if name in ("schema_columns", "mcp__dbx__schema_columns"):
            return dict(ok=False, next_action=DBX_HINT, matches=["fr_schema_columns"])
        from .routing import search
        topic,matches=search(name)
        return dict(ok=False, profile=topic,matches=matches or _suggest(name),
                    choices=[dict(tool=k,purpose=(CATALOG[k][0] or '').split('。')[0][:80]) for k in matches],
                    next_action="用准确名称查询声明。客户端未刷新可用 fr_run_tool 调用。")
    desc, validator = CATALOG[name]
    result = dict(ok=True, tool=name, description=desc, input_schema=validator.schema,
                  scope="检查声明、参数、目标冲突、SQL 简洁性、CASE 理由和可解析字段。未执行查询或写入。完整模板检查请在支持的工具传 dry_run=true")
    if name=='fr_build_form':
        result['form_guide']=CATALOG['fr_build_writeback'][0]
    if name=='fr_build_dashboard':
        result['step_tools']=['fr_add_fvs_widget','fr_set_fvs_layout','fr_set_fvs_style','fr_edit_fvs_table',
                             'fr_set_fvs_linkage','fr_set_fvs_refresh','fr_create_dataset']
    if name in EXAMPLES:
        result["example"] = EXAMPLES[name]
    if name in ('fr_create_blank_fvs','fr_build_fvs','fr_add_fvs_widget','fr_inspect_fvs','fr_set_fvs_style'):
        from .fvs_design import guide
        result['design_guide']=guide()
    if arguments is not None:
        checks = {}
        reason = diagnose(name, arguments, preflight=True, checks=checks)
        if not reason and name in TRIALS:
            if Settings.load().reportlets_dir:
                result["scope"] = "根据实际模板在内存检查，未写文件或执行提交。发布时重新检查源版本和输出路径"
                reason = _trial(name, arguments, result)
            else:
                reason = "P001 未配置模板目录，无法核实模板状态，请检查 FR_REPORTLETS_DIR 或 FR_HOME"
        if checks:
            result["field_checks"] = checks
        result.update(valid=not reason, ok=not reason)
        if reason:
            result["error"] = reason
    return result
