"""Shared static checks for an on-disk template or an unpublished CPT candidate."""
from __future__ import annotations

from typing import Any

from . import datasets
from .config import to_viewlet_relpath
from .gates import run_frm_gate, run_js_gate, run_sql_gate


def validate_xml_info(info, target, cfg, verbose=False, *, enforce_simplicity=False):
    def _compact_gate(rep: dict[str, Any]) -> dict[str, Any]:
        if verbose:
            return rep
        issues = [c for c in rep.get("checks", []) if c.get("level") in ("FAIL", "WARN")]
        return {
            "passed": rep["passed"],
            "fail_count": rep["fail_count"],
            "warn_count": rep["warn_count"],
            "issues": issues,
        }

    sql_reports: list[dict[str, Any]] = []
    all_sql_ok = True
    for ds in info["datasets"]:
        if not ds["sql"]:
            continue
        rep = run_sql_gate(
            ds["sql"],
            params=ds["declared_params"] or None,
            mode="proc" if ds["class"] == datasets.CLASSES["procedure"] else "dataset",
            settings=cfg,
        )
        if not rep["passed"]:
            all_sql_ok = False
        sql_reports.append({"dataset": ds["name"], **_compact_gate(rep)})

    js_reports: list[dict[str, Any]] = []
    all_js_ok = True
    for ev in info["js_events"]:
        js_text = ev["js"]
        if "事件类型" not in "\n".join(js_text.splitlines()[:8]):
            js_text = f"// 事件类型：{ev['event']} | 位置：{ev['widget']}（{info['template_kind']}）\n{js_text}"
        rep = run_js_gate(js_text, settings=cfg)
        if not rep["passed"]:
            all_js_ok = False
        js_reports.append({"widget": ev["widget"], "event": ev["event"], **_compact_gate(rep)})

    frm_report = None
    frm_ok = True
    if target.suffix.lower() == ".frm":
        frm_report = run_frm_gate(target, settings=cfg)
        frm_ok = bool(frm_report.get("passed"))

    xml_sem = info.get("xml_semantics") or {"passed": True, "fail_count": 0, "warn_count": 0, "issues": []}
    writeback = info.get("writeback")
    writeback_ok = writeback is None or writeback["passed"]
    passed = writeback_ok and bool(info["hygiene"]["healthy"]) and bool(xml_sem["passed"]) and all_sql_ok and all_js_ok and frm_ok

    business = {key: info[key] for key in ("param_linkage", "grid_logic", "sql_simplicity", "pagination",
                                         "param_expressions") if key in info}
    # The explicit quality audit is strict. Reusing inherited SQL while editing a
    # widget or exporting a file is allowed. New SQL is checked at the MCP boundary.
    failed = [key for key, result in business.items() if not result["passed"]
              and (key not in ("sql_simplicity","pagination","param_expressions") or enforce_simplicity)
              and (key != "param_expressions" or result["fail_count"])]
    if passed and failed:
        passed = False
        next_action = "请修复静态检查问题 " + "、".join(failed) + "。未执行数据场景或在线预览。"
        if "pagination" in failed:
            next_action += "请用 fr_check_pagination 传入展开数，检查尺寸和可用纸幅。"
        if "param_expressions" in failed:
            next_action += "请用 fr_check_param_expressions 定位数据集和参数。"
    elif passed and business.get("pagination",{}).get("warn_count"):
        next_action = "请用 fr_check_pagination 核对展开后分页，FRDemo 交叉表用 fr_check_crosstab 检查交叉格是否需要求和。"
    elif passed and business.get("param_linkage", {}).get("links"):
        next_action = "静态检查通过，请核对警告并用 fr_test_param_scenarios 测试 FRDemo，再用 fr_preview_verify 核对 CSV"
    elif passed:
        next_action = "静态检查通过，请核对警告并调用 fr_preview_check(format='csv') 进行实时数据与公式体检"
    elif not xml_sem["passed"]:
        next_action = f"存在 XML 语义错误（{xml_sem['issues'][0]['code']}）：{xml_sem['issues'][0].get('fix_hint', '')}"
    elif not writeback_ok:
        next_action = "存在填报配置问题；请用 fr_validate_writeback 核对字段、匹配键和提交事件。未执行任何提交。"
    elif not all_sql_ok:
        bad_ds = next((r["dataset"] for r in sql_reports if not r["passed"]), "")
        next_action = f"数据集 {bad_ds} 存在 SQL FAIL，请修复后用 fr_patch_dataset_sql 更新"
    elif not all_js_ok:
        bad_w = next((r["widget"] for r in js_reports if not r["passed"]), "")
        next_action = f"控件 {bad_w} 存在 JS FAIL，请修复后用 fr_patch_js_event 更新"
    else:
        next_action = "存在文件卫生或 FRM 门禁问题，请按 issues 提示修复后复检"

    if business.get("sql_simplicity",{}).get("missing_reasons"):
        next_action = next_action.rstrip("。") + "。已有 CASE 缺少保留理由，改写前请按 sql_simplicity.cases 逐项核对帆软原生替代方案。"
    return {
        **business,
        "preview": "not_verified",
        "scenario_status": "not_run",
        "passed": passed,
        "viewlet": to_viewlet_relpath(target, cfg),
        "template_kind": info["template_kind"],
        "hygiene": info["hygiene"],
        "xml_semantics": xml_sem,
        "param_consistency": info["param_consistency"],
        "sql_gates": sql_reports,
        "writeback": writeback,
        "js_gates": js_reports,
        "frm_gate": frm_report,
        "next_action": next_action,
    }
