from __future__ import annotations

from lxml import etree as XML
import pytest

from finereport_mcp import cells, grid_engine
from finereport_mcp.config import Settings
from finereport_mcp.data_columns import AGGREGATION_TO_CLASS
from finereport_mcp.grid_engine import StyleRegistry, edit_cpt_grid, inspect_grid
from finereport_mcp.storage import dump_xml, parse_xml


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("FR_REPORTLETS_DIR", str(tmp_path))
    monkeypatch.setenv("FR_MCP_ENV_FILE", str(tmp_path / "unused.env"))
    monkeypatch.setenv("FR_RELEASE_VERSION", "11.5.0")
    return Settings.load()


def _template(path, *, condition=True, aggregation="count", condition_column="region", extra=True):
    root = XML.Element("WorkBook", releaseVersion="11.0.0")
    mapping = XML.SubElement(root, "TableDataMap")
    for name, query in (("ds1", "SELECT region, amount, key FROM sales"),
                        ("ds2", "SELECT region, amount, key FROM archive"),
                        ("dynamic", "SELECT * FROM dynamic_source")):
        td = XML.SubElement(mapping, "TableData", name=name, **{"class": "com.fr.data.impl.DBTableData"})
        XML.SubElement(td, "Parameters")
        XML.SubElement(td, "Query").text = XML.CDATA(query)
    report = XML.SubElement(root, "Report", name="明细")
    grid = XML.SubElement(report, "CellElementList")
    cell = XML.SubElement(grid, "C", c="0", r="0")
    o = XML.SubElement(cell, "O", t="DSColumn")
    XML.SubElement(o, "Attributes", dsName="ds1", columnName="amount")
    if condition:
        cond = XML.SubElement(o, "Condition", **{"class": "com.fr.data.condition.CommonCondition"})
        XML.SubElement(cond, "CNUMBER").text = XML.CDATA("1")
        XML.SubElement(cond, "CNAME").text = XML.CDATA(condition_column)
        compare = XML.SubElement(cond, "Compare", op="0")
        XML.SubElement(compare, "SimpleDSColumn", dsName="ds1", columnName=condition_column)
    XML.SubElement(o, "Complex")
    rg = XML.SubElement(o, "RG", **{"class": "com.fr.report.cell.cellattr.core.group.SummaryGrouper"})
    XML.SubElement(rg, "FN").text = XML.CDATA(AGGREGATION_TO_CLASS[aggregation])
    params = XML.SubElement(o, "Parameters")
    param = XML.SubElement(params, "Parameter")
    XML.SubElement(param, "Attributes", name="keep")
    XML.SubElement(param, "O").text = XML.CDATA("value")
    sort = XML.SubElement(o, "cellSortAttr")
    expressions = XML.SubElement(sort, "sortExpressions")
    XML.SubElement(expressions, "cellSortExpression", sortRule="升序", sortArea="B1")
    if extra:
        XML.SubElement(o, "CustomExtension", flag="keep").text = XML.CDATA("unknown payload")
    XML.SubElement(cell, "PrivilegeControl")
    XML.SubElement(cell, "Expand", dir="0")
    formula = XML.SubElement(grid, "C", c="1", r="0")
    formula_o = XML.SubElement(formula, "O", t="XMLable", **{"class": "com.fr.base.Formula"})
    XML.SubElement(formula_o, "Attributes").text = XML.CDATA("=A1+1")
    XML.SubElement(formula, "Expand")
    XML.SubElement(root, "StyleList")
    path.write_bytes(dump_xml(root))
    return path


def _run(src, dst, operations, cfg):
    return edit_cpt_grid(src, dst, operations, settings=cfg)


def test_legacy_rebind_reproduces_filter_loss_and_count_to_sum(tmp_path):
    src = _template(tmp_path / "source.cpt")
    original = parse_xml(src.read_bytes())
    old_o = original.find(".//C[@c='0']/O")
    legacy_o = parse_xml(grid_engine._build_cell_xml(
        {"coord": "A1", "ds_col": "ds1.amount", "mode": "summary"}, StyleRegistry()
    )).find("O")
    assert old_o.find("Condition") is not None
    assert old_o.findtext("RG/FN") == AGGREGATION_TO_CLASS["count"]
    # v0.8.0's update path replaced the complete O node with this fresh node.
    assert legacy_o.find("Condition") is None
    assert legacy_o.findtext("RG/FN").strip() == AGGREGATION_TO_CLASS["sum"]


def test_same_field_rebind_preserves_filters_aggregation_and_extensions(tmp_path, cfg):
    src = _template(tmp_path / "source.cpt")
    before = src.read_bytes()
    dst = tmp_path / "candidate.cpt"
    result = _run(src, dst, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount"}], cfg)
    assert result["ok"], result
    assert result["warnings"] == []
    assert src.read_bytes() == before
    old_o = parse_xml(before).find(".//C[@c='0']/O")
    new_o = parse_xml(dst.read_bytes()).find(".//C[@c='0']/O")
    assert XML.tostring(new_o.find("Condition")) == XML.tostring(old_o.find("Condition"))
    assert new_o.findtext("RG/FN") == old_o.findtext("RG/FN")
    assert new_o.find("Parameters/Parameter/Attributes").get("name") == "keep"
    assert new_o.find("cellSortAttr/sortExpressions/cellSortExpression").get("sortArea") == "B1"
    assert new_o.find("CustomExtension").text == "unknown payload"

    explicit = tmp_path / "candidate-explicit-mode.cpt"
    result = _run(src, explicit, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount",
                                  "mode": "summary"}], cfg)
    assert result["ok"], result
    assert parse_xml(explicit.read_bytes()).findtext(".//C[@c='0']/O/RG/FN").strip() == AGGREGATION_TO_CLASS["count"]

    styled = tmp_path / "candidate-style.cpt"
    style_result = _run(src, styled, [{"op": "set_cell", "coord": "A1", "style": {"bold": True}}], cfg)
    assert style_result["ok"], style_result
    assert parse_xml(styled.read_bytes()).find(".//C[@c='0']/O/Condition") is not None
    assert parse_xml(styled.read_bytes()).findtext(".//C[@c='0']/O/RG/FN").strip() == AGGREGATION_TO_CLASS["count"]

    object_bound = tmp_path / "candidate-object.cpt"
    object_result = _run(src, object_bound, [{"op": "set_cell", "coord": "A1",
        "ds_col": {"dataset": "ds1", "column": "amount"}}], cfg)
    assert object_result["ok"], object_result


@pytest.mark.parametrize("aggregation", ["sum", "count", "average", "min", "max"])
def test_explicit_aggregation_functions(aggregation, tmp_path, cfg):
    src = _template(tmp_path / "source.cpt")
    dst = tmp_path / f"{aggregation}.cpt"
    result = _run(src, dst, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount",
                              "mode": "summary", "aggregation": aggregation}], cfg)
    assert result["ok"], result
    assert parse_xml(dst.read_bytes()).findtext(".//C[@c='0']/O/RG/FN") == AGGREGATION_TO_CLASS[aggregation]


def test_mode_changes_preserve_other_column_configuration_and_report_default(tmp_path, cfg):
    src = _template(tmp_path / "source.cpt")
    dst = tmp_path / "list.cpt"
    result = _run(src, dst, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount", "mode": "list"}], cfg)
    assert result["ok"], result
    o = parse_xml(dst.read_bytes()).find(".//C[@c='0']/O")
    assert o.find("Condition") is not None
    assert o.find("Parameters/Parameter") is not None
    assert o.find("cellSortAttr/sortExpressions/cellSortExpression") is not None
    assert o.find("CustomExtension") is not None
    assert o.find("RG/FN") is None

    no_summary = _template(tmp_path / "nonsummary.cpt", aggregation="sum")
    no_summary_root = parse_xml(no_summary.read_bytes())
    group_o = no_summary_root.find(".//C[@c='0']/O")
    group_o.find("RG").set("class", "com.fr.report.cell.cellattr.core.group.FunctionGrouper")
    group_o.find("RG/FN").getparent().remove(group_o.find("RG/FN"))
    no_summary.write_bytes(dump_xml(no_summary_root))
    defaulted = _run(no_summary, tmp_path / "defaulted.cpt",
                     [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount", "mode": "summary"}], cfg)
    assert defaulted["ok"], defaulted
    assert "aggregation defaulted to sum" in defaulted["warnings"]
    assert parse_xml((tmp_path / "defaulted.cpt").read_bytes()).findtext(".//C[@c='0']/O/RG/FN") == AGGREGATION_TO_CLASS["sum"]


@pytest.mark.parametrize("aggregation", ["bogus", "", None])
def test_invalid_aggregation_is_rejected_before_output(aggregation, tmp_path, cfg):
    src = _template(tmp_path / "source.cpt")
    dst = tmp_path / "bad.cpt"
    with pytest.raises(ValueError):
        _run(src, dst, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount",
                         "mode": "summary", "aggregation": aggregation}], cfg)
    assert not dst.exists()


def test_non_summary_aggregation_and_missing_fields_are_blocked(tmp_path, cfg):
    src = _template(tmp_path / "source.cpt")
    dst = tmp_path / "bad.cpt"
    with pytest.raises(ValueError):
        _run(src, dst, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount",
                         "mode": "list", "aggregation": "sum"}], cfg)
    with pytest.raises(ValueError):
        _run(src, dst, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.no_such_column"}], cfg)
    with pytest.raises(ValueError, match="D002"):
        _run(src, dst, [{"op": "set_cell", "coord": "A1", "ds_col": "dynamic.amount"}], cfg)
    assert not dst.exists()


def test_dataset_change_retargets_only_verified_condition_references(tmp_path, cfg):
    src = _template(tmp_path / "source.cpt")
    dst = tmp_path / "valid.cpt"
    result = _run(src, dst, [{"op": "set_cell", "coord": "A1", "ds_col": "ds2.amount"}], cfg)
    assert result["ok"], result
    o = parse_xml(dst.read_bytes()).find(".//C[@c='0']/O")
    assert o.find("Condition/Compare/SimpleDSColumn").get("dsName") == "ds2"

    invalid = _template(tmp_path / "invalid.cpt", condition_column="missing")
    blocked = tmp_path / "blocked.cpt"
    with pytest.raises(ValueError, match="D002"):
        _run(invalid, blocked, [{"op": "set_cell", "coord": "A1", "ds_col": "ds2.amount"}], cfg)
    assert not blocked.exists()


def test_unknown_dataset_schema_blocks_cross_dataset_condition_rebind(tmp_path, cfg):
    src = _template(tmp_path / "source.cpt")
    dst = tmp_path / "blocked.cpt"
    with pytest.raises(ValueError, match="D002"):
        _run(src, dst, [{"op": "set_cell", "coord": "A1", "ds_col": "dynamic.amount"}], cfg)
    assert not dst.exists()


def test_semantic_diff_blocks_unrequested_formula_change(tmp_path, cfg, monkeypatch):
    src = _template(tmp_path / "source.cpt")
    dst = tmp_path / "blocked.cpt"
    original_merge = grid_engine._merge_ds_column

    def corrupt_other_formula(old_o, spec, root):
        result, warnings = original_merge(old_o, spec, root)
        formula = root.find(".//C[@c='1']/O/Attributes")
        formula.text = XML.CDATA("=A1+999")
        return result, warnings

    monkeypatch.setattr(grid_engine, "_merge_ds_column", corrupt_other_formula)
    result = _run(src, dst, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount"}], cfg)
    assert result["ok"] is False and result["code"] == "V001"
    assert any(d["coord"] == "B1" and d["field"] == "formula" for d in result["changed_outside_request"])
    assert not dst.exists()


def test_semantic_diff_blocks_unrequested_aggregation_change(tmp_path, cfg, monkeypatch):
    src = _template(tmp_path / "source.cpt")
    dst = tmp_path / "blocked.cpt"
    original_merge = grid_engine._merge_ds_column

    def corrupt_aggregation(old_o, spec, root):
        result, warnings = original_merge(old_o, spec, root)
        result.find("RG/FN").text = XML.CDATA(AGGREGATION_TO_CLASS["sum"])
        return result, warnings

    monkeypatch.setattr(grid_engine, "_merge_ds_column", corrupt_aggregation)
    result = _run(src, dst, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount"}], cfg)
    assert result["ok"] is False and result["code"] == "V001"
    assert any(d["coord"] == "A1" and d["field"] == "aggregation" and d["code"] == "D003"
               for d in result["changed_outside_request"])
    assert not dst.exists()


def test_semantic_diff_blocks_unrequested_filter_and_style_changes(tmp_path, cfg, monkeypatch):
    src = _template(tmp_path / "source.cpt")
    original_merge = grid_engine._merge_ds_column

    def corrupt_filter(old_o, spec, root):
        result, warnings = original_merge(old_o, spec, root)
        result.remove(result.find("Condition"))
        return result, warnings

    monkeypatch.setattr(grid_engine, "_merge_ds_column", corrupt_filter)
    result = _run(src, tmp_path / "filter-blocked.cpt",
                  [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount"}], cfg)
    assert result["code"] == "V001"
    assert any(change["coord"] == "A1" and change["field"] == "filter"
               for change in result["changed_outside_request"])

    monkeypatch.setattr(grid_engine, "_merge_ds_column", original_merge)
    original_patch = grid_engine._patch_style

    def corrupt_style(cell, spec, registry):
        original_patch(cell, spec, registry)
        style = registry.styles[int(cell.get("s"))]
        root = parse_xml(f"<StyleList>{style}</StyleList>")
        root.find("Style/Format")
        node = root.find("Style/FRFont")
        node.set("underline", "true")
        registry.styles[int(cell.get("s"))] = XML.tostring(root.find("Style"), encoding="unicode")

    monkeypatch.setattr(grid_engine, "_patch_style", corrupt_style)
    style_result = _run(src, tmp_path / "style-blocked.cpt",
                         [{"op": "set_cell", "coord": "A1", "style": {"bold": True}}], cfg)
    assert style_result["code"] == "V001"
    assert any(change["coord"] == "A1" and change["field"] == "style:underline"
               for change in style_result["changed_outside_request"])


def test_grid_and_cell_inspection_include_data_column_summary(tmp_path, cfg):
    src = _template(tmp_path / "inspect.cpt")
    grid = inspect_grid(src)
    entry = next(x for x in grid["cells"] if x["coord"] == "A1")
    summary = entry["data_column"]
    assert summary["binding"] == "ds1.amount" and summary["mode"] == "summary"
    assert summary["aggregation"] == "count"
    assert summary["filter"]["present"] and summary["filter"]["references"] == [{"dataset": "ds1", "column": "region"}]
    assert summary["sort"] and summary["parameters"] and summary["unknown_nodes"]
    inspected = cells.fr_inspect_cell_properties("inspect.cpt", "A1")
    assert inspected["data_column"]["aggregation"] == "count"
    assert inspected["content"]["aggregation"] == "count"


def test_new_column_defaults_and_explicit_aggregation_only(tmp_path, cfg):
    src = _template(tmp_path / "new.cpt")
    first, second = tmp_path / "mixed.cpt", tmp_path / "changed.cpt"
    result = _run(src, first, [
        {"op": "set_cell", "coord": "C1", "ds_col": {"ds": "ds1", "col": "key"}, "mode": "summary"},
        {"op": "set_cell", "c": 3, "r": 0, "ds_col": "ds1.amount", "aggregation": "min"},
        {"op": "set_cell", "coord": "E1", "ds_col": "ds1.key"},
    ], cfg)
    assert result["ok"], result
    assert result["warnings"] == ["aggregation defaulted to sum"]
    columns = {x["coord"]: x["data_column"] for x in inspect_grid(first)["cells"] if "data_column" in x}
    assert [columns[k]["aggregation"] for k in ("C1", "D1", "E1")] == ["sum", "min", None]
    assert columns["E1"]["mode"] == "list"
    result = _run(first, second, [{"op": "set_cell", "coord": "A1", "aggregation": "average"},
                                 {"op": "set_cell", "coord": "E1", "mode": "summary"}], cfg)
    assert result["ok"] and result["warnings"] == ["aggregation defaulted to sum"]
    value = parse_xml(second.read_bytes())
    assert value.findtext(".//C[@c='0']/O/RG/FN") == AGGREGATION_TO_CLASS["average"]
    assert value.find(".//C[@c='4']/O/RG/Attr[@divideMode]") is None
    with pytest.raises(ValueError):
        _run(first, tmp_path / "non-summary.cpt", [{"op": "set_cell", "coord": "E1", "aggregation": "max"}], cfg)


def test_new_workbook_aggregation_defaults_and_validation(tmp_path, cfg):
    data = [{"name": "ds1", "sql": "SELECT region, amount FROM sales WHERE region IS NOT NULL"}]
    spec = {"datasets": data, "cells": [{"coord": "A1", "ds_col": "ds1.amount", "mode": "summary"}]}
    out = tmp_path / "book.cpt"
    result = grid_engine.build_cpt_from_spec(out, spec, settings=cfg)
    assert result["ok"] and result["warnings"] == ["aggregation defaulted to sum"]
    assert inspect_grid(out)["cells"][0]["aggregation"] == "sum"
    bad = tmp_path / "missing.cpt"
    spec["cells"][0]["ds_col"] = "ds1.unlisted"
    with pytest.raises(ValueError):
        grid_engine.build_cpt_from_spec(bad, spec, settings=cfg)
    assert not bad.exists()


@pytest.mark.parametrize("issue", ["missing", "other-cname", "opaque", "formula", "duplicate", "dynamic",
                                   "expression", "positional", "ambiguous", "unknown-ref"])
def test_condition_proof_rejects_unproven_references_even_within_dataset(tmp_path, cfg, issue):
    src, out = tmp_path / "proof.cpt", tmp_path / "no.cpt"
    _template(src, condition_column="missing" if issue == "missing" else "region")
    root = parse_xml(src.read_bytes())
    o = root.find(".//C[@c='0']/O")
    condition = o.find("Condition")
    query = root.find("TableDataMap/TableData/Query")
    if issue == "other-cname":
        condition.find("CNAME").text = "missing"
    if issue == "opaque":
        XML.SubElement(condition, "UnknownColumn", columnName="region")
    if issue == "formula":
        XML.SubElement(condition, "Formula", expression="old.missing")
    if issue == "duplicate":
        XML.SubElement(o, "Condition", **{"class": "custom"})
    if issue == "dynamic":
        query.text = "SELECT * FROM data"
    if issue == "expression":
        query.text = "SELECT key, amount + region FROM sales"
    if issue == "positional":
        condition.find("CNUMBER").text = "99"
    if issue == "ambiguous":
        query.text = "SELECT key, region, region FROM sales"
    if issue == "unknown-ref":
        condition.find("Compare/SimpleDSColumn").set("dsName", "absent")
    src.write_bytes(dump_xml(root))
    before = src.read_bytes()
    with pytest.raises(ValueError, match="D002"):
        _run(src, out, [{"op": "set_cell", "coord": "B1", "formula": "=A1+5"},
                        {"op": "set_cell", "coord": "A1", "ds_col": "ds1.key"}], cfg)
    assert src.read_bytes() == before and not out.exists()


@pytest.mark.parametrize("bad", [None, {"ds": "ds1", "col": 3}, {"ds": "ds1", "column": "key", "col": "amount"},
                                 {"ds": "ds1", "col": "key", "extra": "typo"}, "ds1."])
def test_bad_binding_never_creates_a_target(tmp_path, cfg, bad):
    src, out = _template(tmp_path / "bad-bind.cpt"), tmp_path / "no.cpt"
    with pytest.raises(ValueError):
        _run(src, out, [{"op": "set_cell", "coord": "A1", "ds_col": bad}], cfg)
    assert not out.exists()


def test_implicit_condition_and_nonbinding_fields_survive(tmp_path, cfg):
    src, out = _template(tmp_path / "attrs.cpt"), tmp_path / "ok.cpt"
    root = parse_xml(src.read_bytes())
    o = root.find(".//C[@c='0']/O")
    c = o.find("Condition")
    c.find("CNUMBER").text = "0"
    cmp = c.find("Compare")
    cmp.remove(cmp[0])
    XML.SubElement(cmp, "O").text = "east"
    for tag in ("Result", "Dictionary", "SortFormula", "Validation"):
        XML.SubElement(o, tag, flag="keep")
    XML.SubElement(o.find("Attributes"), "Extension", special="preserve")
    o.find("RG/FN").set("version", "keep")
    src.write_bytes(dump_xml(root))
    result = _run(src, out, [{"op": "set_cell", "coord": "A1", "ds_col": "ds2.key",
                              "expand": "horizontal", "left_parent": "none", "top_parent": "B1",
                              "highlights": [{"op": ">", "value": 0, "bold": True}],
                              "aggregation": "max"}], cfg)
    assert result["ok"], result
    actual = parse_xml(out.read_bytes()).find(".//C[@c='0']/O")
    for tag in ("Condition", "Result", "Dictionary", "SortFormula", "Validation", "Attributes/Extension"):
        assert XML.tostring(actual.find(tag)) == XML.tostring(o.find(tag))
    assert actual.find("RG/FN").get("version") == "keep"
    summary = inspect_grid(out)["cells"][0]["data_column"]
    props = cells.fr_inspect_cell_properties(out.name, "A1")
    assert summary == props["data_column"]
    assert props["conditions"] and summary["filter"]["references"] == [{"dataset": "ds2", "column": "region"}]
    assert summary["expand"] == "horizontal" and summary["parents"]["up"] == "B1"
    assert summary["parents"]["left_default"] == "false" and len(summary["sort"]) == 2


def test_old_group_class_and_unknown_function_extensions(tmp_path, cfg):
    src, out = _template(tmp_path / "old.cpt"), tmp_path / "same.cpt"
    root = parse_xml(src.read_bytes())
    rg = root.find(".//C[@c='0']/O/RG")
    rg.set("class", "com.fr.report.cellElement.core.SummaryGrouper")
    rg.find("FN").set("vendor", "retain")
    src.write_bytes(dump_xml(root))
    result = _run(src, out, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount", "mode": "summary"}], cfg)
    assert result["ok"], result
    assert XML.tostring(parse_xml(out.read_bytes()).find(".//C[@c='0']/O/RG")) == XML.tostring(rg)
    blocked = tmp_path / "lost.cpt"
    with pytest.raises(ValueError):
        _run(src, blocked, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount", "mode": "list"}], cfg)
    assert not blocked.exists()


def test_exclusive_destination_and_partial_batch(tmp_path, cfg):
    src, taken = _template(tmp_path / "source.cpt"), tmp_path / "exists.cpt"
    before = src.read_bytes()
    taken.write_bytes(b"do not touch")
    op = {"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount"}
    for target in (taken, src):
        with pytest.raises(FileExistsError):
            _run(src, target, [op], cfg)
    missing = tmp_path / "no" / "failed.cpt"
    with pytest.raises(ValueError):
        _run(src, missing, [op, dict(op, aggregation="median")], cfg)
    assert src.read_bytes() == before and taken.read_bytes() == b"do not touch"
    assert not missing.parent.exists()


@pytest.mark.parametrize("fault", ["binding", "class", "nested", "fn_attr", "fn_extra", "second_condition", "expand",
                                   "parent", "condition-style", "workbook", "wrong-aggregation", "candidate-bytes"])
def test_diff_checks_unrequested_fields_and_request_values(tmp_path, cfg, monkeypatch, fault):
    src = _template(tmp_path / "fault.cpt")
    out, before = tmp_path / "blocked" / "candidate.cpt", src.read_bytes()
    original_merge = grid_engine._merge_ds_column
    original_dump = grid_engine.dump_xml

    def corrupt(old_o, spec, root):
        o, warnings = original_merge(old_o, spec, root)
        if fault == "binding":
            o.find("Attributes").set("columnName", "key")
        elif fault == "class":
            o.set("class", "vendor")
        elif fault == "nested":
            XML.SubElement(o.find("Attributes"), "Ref", coord="B2")
        elif fault == "fn_attr":
            o.find("RG/FN").set("unknown", "changed")
        elif fault == "fn_extra":
            XML.SubElement(o.find("RG"), "FN").text = "changed"
        elif fault == "second_condition":
            XML.SubElement(o, "Condition", extra="injected")
        elif fault == "expand":
            root.find(".//C[@c='1']/Expand").set("dir", "1")
        elif fault == "parent":
            root.find(".//C[@c='0']/Expand").set("up", "B1")
        elif fault == "condition-style":
            XML.SubElement(o.getparent(), "HighlightList", extra="changed")
        elif fault == "workbook":
            XML.SubElement(root, "HiddenDependency", value="=A1")
        elif fault == "wrong-aggregation":
            o.find("RG/FN").text = AGGREGATION_TO_CLASS["sum"]
        return o, warnings

    monkeypatch.setattr(grid_engine, "_merge_ds_column", corrupt)
    if fault == "candidate-bytes":
        monkeypatch.setattr(grid_engine, "dump_xml", lambda r: original_dump(r).replace(b"=A1+8", b"=A1+9"))
    op = {"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount", "left_parent": "none"}
    if fault == "wrong-aggregation":
        op["aggregation"] = "min"
    result = _run(src, out, [{"op": "set_cell", "coord": "B1", "formula": "=A1+8"}, op], cfg)
    assert result.get("code") == "V001", result
    assert all({"sheet", "block", "coord", "field", "before", "after"} <= set(d)
               for d in result["changed_outside_request"])
    assert not out.parent.exists() and "output_viewlet" not in result and src.read_bytes() == before


def test_canonical_order_is_not_a_business_change(tmp_path):
    from finereport_mcp.data_columns import canonical_xml
    left = parse_xml(b'<Extension x="1" y="2">\n <Tag> keep </Tag>\n</Extension>')
    right = parse_xml(b'<Extension y="2" x="1"><Tag> keep </Tag></Extension>')
    assert canonical_xml(left) == canonical_xml(right)
    right.find("Tag").text = "keep"
    assert canonical_xml(left) != canonical_xml(right)


# v0.8.2: exercise the edges of the same data-column and difference contract.
def test_insert_and_then_edit_identical_coordinates_across_sheets_and_blocks(tmp_path, cfg, monkeypatch):
    from copy import deepcopy
    src, out = _template(tmp_path / "many.cpt"), tmp_path / "new.cpt"
    root = parse_xml(src.read_bytes())
    report = XML.SubElement(root, "Report", name="分块")
    for _ in range(2):
        XML.SubElement(report, "Block").append(deepcopy(root.find("Report/CellElementList")))
    src.write_bytes(dump_xml(root))
    ops = [{"op": "set_cell", "sheet": "分块", "block": 1, "coord": "A1", "aggregation": "max"},
           {"op": "set_cell", "coord": "A1", "aggregation": "average"},
           {"op": "insert_column", "at_col": "A", "header": {"row": 1, "text": "插入"}},
           {"op": "set_cell", "coord": "B1", "ds_col": "ds1.amount"}]
    result = _run(src, out, ops, cfg)
    assert result["ok"], result
    assert inspect_grid(out)["cells"][0]["aggregation"] == "average"
    assert inspect_grid(out, sheet="分块", block=1)["cells"][0]["aggregation"] == "max"
    assert inspect_grid(out, sheet="分块")["cells"][0]["aggregation"] == "count"
    original = grid_engine._insert_column

    def corrupt(*args, **kwargs):
        at = original(*args, **kwargs)
        cells = args[1]
        cells.find("C[@c='1']/O/Condition/CNAME").text = "wrong"
        cells.find("C[@c='0']/O").set("extra", "injected")
        other = args[0].getparent().find("Report[@name='分块']/Block/CellElementList")
        other.find("C[@c='0']/O/RG/FN").text = AGGREGATION_TO_CLASS["max"]
        return at

    monkeypatch.setattr(grid_engine, "_insert_column", corrupt)
    denied = tmp_path / "bad.cpt"
    result = _run(src, denied, ops, cfg)
    assert result.get("code") == "V001" and not denied.exists()
    locations = {(d["sheet"], d["block"], d["coord"]) for d in result["changed_outside_request"]}
    assert {("明细", 0, "A1"), ("明细", 0, "B1"), ("分块", 0, "A1")} <= locations


@pytest.mark.parametrize("tag", ["Dictionary", "Result", "ResultSetFilter", "Parameters",
                                 "cellSortAttr", "CustomExtension", "SortFormula"])
def test_unrequested_column_children_are_compared_even_in_explicit_mode_edit(tmp_path, cfg, monkeypatch, tag):
    src = _template(tmp_path / "extensions.cpt")
    root = parse_xml(src.read_bytes())
    o = root.find(".//C/O")
    if o.find(tag) is None:
        XML.SubElement(o, tag, marker="original")
    src.write_bytes(dump_xml(root))
    old = grid_engine._merge_ds_column

    def corrupt(*args):
        col, warnings = old(*args)
        col.find(tag).set("marker", "changed")
        return col, warnings

    monkeypatch.setattr(grid_engine, "_merge_ds_column", corrupt)
    dst = tmp_path / "blocked.cpt"
    result = _run(src, dst, [{"op": "set_cell", "coord": "A1", "mode": "summary", "aggregation": "max"}], cfg)
    assert result.get("code") == "V001" and not dst.exists()


def test_known_dormant_function_is_inherited_not_defaulted(tmp_path, cfg):
    src, dst = _template(tmp_path / "inactive.cpt"), tmp_path / "active.cpt"
    root = parse_xml(src.read_bytes())
    rg = root.find(".//C/O/RG")
    rg.set("class", "com.fr.report.cell.cellattr.core.group.FunctionGrouper")
    src.write_bytes(dump_xml(root))
    result = _run(src, dst, [{"op": "set_cell", "coord": "A1", "mode": "summary"}], cfg)
    assert result["ok"] and not result["warnings"], result
    assert inspect_grid(dst)["cells"][0]["aggregation"] == "count"


def test_multiple_edits_use_the_current_mode_and_not_the_starting_function(tmp_path, cfg):
    src = _template(tmp_path / "multiple.cpt")
    out = tmp_path / "out.cpt"
    ops = [{"op": "set_cell", "coord": "A1", "mode": mode} for mode in ("list", "group", "summary")]
    result = _run(src, out, ops, cfg)
    assert result["ok"] and result["warnings"] == ["aggregation defaulted to sum"], result
    assert inspect_grid(out)["cells"][0]["aggregation"] == "sum"


def test_cross_dataset_retarget_does_not_touch_an_unrelated_reference(tmp_path, cfg):
    src, out = _template(tmp_path / "external.cpt"), tmp_path / "moved.cpt"
    root = parse_xml(src.read_bytes())
    mapping = root.find("TableDataMap")
    other = XML.SubElement(mapping, "TableData", name="other")
    XML.SubElement(other, "ColumnNames").text = "region,,.,,key"
    cond = root.find(".//Condition")
    XML.SubElement(cond.find("Compare"), "AnDSColumn", dsName="other", columnName="key")
    src.write_bytes(dump_xml(root))
    result = _run(src, out, [{"op": "set_cell", "coord": "A1", "ds_col": "ds2.amount"}], cfg)
    assert result["ok"], result
    summary = inspect_grid(out)["cells"][0]["data_column"]
    assert summary["filter"]["references"] == [{"dataset": "ds2", "column": "region"},
                                                {"dataset": "other", "column": "key"}]


@pytest.mark.parametrize("issue", ["mixed-text", "wrong-position", "parameter", "external-parameter", "schema-override"])
def test_mixed_condition_references_cannot_hide_opaque_input(tmp_path, cfg, issue):
    src, out = _template(tmp_path / "ambiguous.cpt"), tmp_path / "no.cpt"
    root = parse_xml(src.read_bytes())
    cond = root.find(".//Condition")
    cond.find("CNUMBER").text = "0"
    compare = cond.find("Compare")
    if issue == "mixed-text":
        compare.text = "=unknown(data)"
    elif issue == "wrong-position":
        root.find("TableDataMap/TableData[@name='ds2']/Query").text = "SELECT key, region, amount FROM archive"
    elif issue == "parameter":
        XML.SubElement(XML.SubElement(compare, "Parameter"), "Attributes", name="private")
    elif issue == "external-parameter":
        compare[0].tail = "=foreign.missing"
    else:
        ds = root.find("TableDataMap/TableData[@name='ds2']")
        XML.SubElement(ds.find("Query"), "DynamicProjection", text="missing")
    src.write_bytes(dump_xml(root))
    with pytest.raises(ValueError, match="D002"):
        _run(src, out, [{"op": "set_cell", "coord": "A1", "ds_col": "ds2.amount"}], cfg)
    assert not out.exists()


def test_indirect_formula_or_style_change_on_chart_binding_is_rejected(tmp_path, cfg, monkeypatch):
    src = _template(tmp_path / "chart.cpt")
    root = parse_xml(src.read_bytes())
    chart = parse_xml('<C c="2" r="0"><O t="CC"><OneValueCDDefinition valueName="amount">'
                      '<TableData><Name>ds1</Name></TableData><Keep formula="=A1"/>'
                      '</OneValueCDDefinition></O><Expand/></C>')
    root.find("Report/CellElementList").append(chart)
    src.write_bytes(dump_xml(root))
    ops = [{"op": "set_chart", "coord": "C1", "binding": {"dataset": "ds2"}}]
    out = tmp_path / "chart-good.cpt"
    assert _run(src, out, ops, cfg)["ok"]
    old = grid_engine._chart

    def corrupt(root, *args):
        old(root, *args)
        root.find(".//Keep").set("formula", "=B1")

    monkeypatch.setattr(grid_engine, "_chart", corrupt)
    dst = tmp_path / "chart-bad.cpt"
    assert _run(src, dst, ops, cfg).get("code") == "V001" and not dst.exists()


def test_nested_style_and_conditional_reference_protected(tmp_path, cfg, monkeypatch):
    src = _template(tmp_path / "styled.cpt")
    root = parse_xml(src.read_bytes())
    cell = root.find(".//C")
    cell.set("s", "0")
    root.find("StyleList").append(parse_xml(
        '<Style><FRFont style="6" name="Legacy"><Vendor ref="A1"/></FRFont>'
        '<Border><Bottom style="2"><color><FineColor color="33"/></color></Bottom></Border></Style>'))
    XML.SubElement(cell, "HighlightList", source="=A1")
    src.write_bytes(dump_xml(root))
    out = tmp_path / "color.cpt"
    result = _run(src, out, [{"op": "set_cell", "coord": "A1", "style": {"border_color": "#112233"}}], cfg)
    assert result["ok"], result
    node = parse_xml(out.read_bytes()).findall("StyleList/Style")[-1].find("Border")
    assert len(node) == 1 and node.find("Bottom").get("style") == "2"
    assert node.find("Bottom/color/FineColor").get("color") == str(int("112233", 16) - (1 << 24))
    old = grid_engine._patch_style

    def corrupt(cell, spec, registry):
        old(cell, spec, registry)
        idx = int(cell.get("s"))
        registry.styles[idx] = registry.styles[idx].replace('ref="A1"', 'ref="Z9"')
        cell.find("HighlightList").set("source", "=B1")

    monkeypatch.setattr(grid_engine, "_patch_style", corrupt)
    out = tmp_path / "no.cpt"
    result = _run(src, out, [{"op": "set_cell", "coord": "A1", "style": {"bold": True}}], cfg)
    assert result["code"] == "V001" and not out.exists()
    assert {"style:extensions", "cell_node:HighlightList"} <= {d["field"] for d in result["changed_outside_request"]}


def test_source_and_destination_races_keep_other_process_edits(tmp_path, cfg, monkeypatch):
    src = _template(tmp_path / "source.cpt")
    old = grid_engine._merge_ds_column
    op = {"op": "set_cell", "coord": "A1", "aggregation": "min"}
    out = tmp_path / "new.cpt"

    def concurrent(*args):
        value = old(*args)
        src.write_bytes(src.read_bytes().replace(b"=A1+1", b"=A1+5"))
        return value

    monkeypatch.setattr(grid_engine, "_merge_ds_column", concurrent)
    assert _run(src, out, [op], cfg).get("code") == "V001"
    assert b"=A1+5" in src.read_bytes() and not out.exists()
    monkeypatch.setattr(grid_engine, "_merge_ds_column", old)
    write = grid_engine._write_lf_utf8

    def create_first(path, text):
        with path.open("xb") as file:
            file.write(b"other writer")
        return write(path, text)

    monkeypatch.setattr(grid_engine, "_write_lf_utf8", create_first)
    with pytest.raises(FileExistsError):
        _run(src, out, [op], cfg)
    assert out.read_bytes() == b"other writer"


def test_request_is_frozen_before_writer_can_change_its_own_scope(tmp_path, cfg, monkeypatch):
    src, out = _template(tmp_path / "scope.cpt"), tmp_path / "bad.cpt"
    op = {"op": "set_cell", "coord": "A1", "ds_col": {"ds": "ds1", "col": "amount"}}
    old = grid_engine._merge_ds_column

    def change_request(o, spec, root):
        spec["aggregation"] = "sum"
        spec["ds_col"]["col"] = "key"
        return old(o, spec, root)

    monkeypatch.setattr(grid_engine, "_merge_ds_column", change_request)
    result = _run(src, out, [op], cfg)
    assert result.get("code") == "V001" and not out.exists()
    assert {item["field"] for item in result["changed_outside_request"]} >= {"binding", "aggregation"}
    assert "aggregation" not in op and op["ds_col"]["col"] == "amount"


def test_formula_edit_does_not_drop_unknown_extensions(tmp_path, cfg):
    src, out = _template(tmp_path / "formula.cpt"), tmp_path / "kept.cpt"
    root = parse_xml(src.read_bytes())
    formula = root.find(".//C[@c='1']/O")
    formula.find("Attributes").set("typeHint", "keep")
    XML.SubElement(formula, "Extension", source="keep")
    src.write_bytes(dump_xml(root))
    result = _run(src, out, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount"},
                             {"op": "set_cell", "coord": "B1", "formula": "=A1+5"}], cfg)
    assert result["ok"], result
    changed = parse_xml(out.read_bytes()).find(".//C[@c='1']/O")
    assert changed.findtext("Attributes").strip() == "=A1+5"
    assert changed.find("Attributes").get("typeHint") == "keep"
    assert changed.find("Extension").get("source") == "keep"


def test_insert_only_shifts_local_references(tmp_path, cfg):
    src, out = _template(tmp_path / "formula.cpt"), tmp_path / "moved.cpt"
    root = parse_xml(src.read_bytes())
    formula = root.find(".//C[@c='1']/O/Attributes")
    formula.text = '=$A$1+SUM(Other!A1:B2)+LOG10(A1)+$A1+IF(A1="B1",1,2)'
    src.write_bytes(dump_xml(root))
    result = _run(src, out, [{"op": "insert_column", "at_col": "A", "header": {"row": 1, "text": "new"}}], cfg)
    assert result["ok"], result
    assert parse_xml(out.read_bytes()).findtext(".//C[@c='2']/O/Attributes") == (
        '=$B$1+SUM(Other!A1:B2)+LOG10(B1)+$B1+IF(B1="B1",1,2)')


def test_unrequested_style_table_extension_blocks_publication(tmp_path, cfg, monkeypatch):
    src, out = _template(tmp_path / "surplus.cpt"), tmp_path / "bad.cpt"
    old = grid_engine._merge_ds_column

    def extra_style(o, spec, root):
        result = old(o, spec, root)
        XML.SubElement(root.find("StyleList"), "Style", unsafeFormula="=A1")
        return result

    monkeypatch.setattr(grid_engine, "_merge_ds_column", extra_style)
    result = _run(src, out, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount"}], cfg)
    assert result.get("code") == "V001" and not out.exists()


def test_correctly_formed_sql_projection_with_a_parameterized_filter(tmp_path, cfg):
    src = _template(tmp_path / "query.cpt")
    root = parse_xml(src.read_bytes())
    query = root.find("TableDataMap/TableData[@name='ds2']/Query")
    query.text = "SELECT a.region, a.amount, a.key FROM archive a WHERE a.region = '${area}'"
    src.write_bytes(dump_xml(root))
    out = tmp_path / "verified.cpt"
    result = _run(src, out, [{"op": "set_cell", "coord": "A1", "ds_col": "ds2.amount"}], cfg)
    assert result["ok"] and parse_xml(out.read_bytes()).find(".//SimpleDSColumn").get("dsName") == "ds2"


def test_inconsistent_position_cannot_pass_on_equal_schemas(tmp_path, cfg):
    src, out = _template(tmp_path / "position.cpt"), tmp_path / "no.cpt"
    root = parse_xml(src.read_bytes())
    # Both datasets list region first. A reference to position 2 can
    # never mean region, even if the two dataset definitions are identical.
    root.find(".//Condition/CNUMBER").text = "2"
    src.write_bytes(dump_xml(root))
    with pytest.raises(ValueError, match="D002"):
        _run(src, out, [{"op": "set_cell", "coord": "A1", "ds_col": "ds2.key"}], cfg)
    assert not out.exists()


@pytest.mark.parametrize("kind", ["operand", "operator", "result-condition", "opaque-condition"])
def test_nested_and_dynamic_filter_references_are_not_proofs(tmp_path, cfg, kind):
    src, out = _template(tmp_path / "opaque.cpt"), tmp_path / "no.cpt"
    root = parse_xml(src.read_bytes())
    binding = root.find(".//C[@c='0']/O")
    cond = binding.find("Condition")
    if kind == "operand":
        XML.SubElement(cond.find("Compare"), "O").text = "prefix ${missing}"
    elif kind == "operator":
        cond.find("Compare").set("op", "${operator}")
    else:
        binding.remove(cond)
        wrapper = XML.SubElement(binding, "Result" if kind == "result-condition" else "LegacyExt")
        wrapper.append(cond)
        cond.find("CNAME").text = "not_in_new_dataset"
    src.write_bytes(dump_xml(root))
    before = src.read_bytes()
    # No-op rebind preserves these opaque nodes; moving them must be refused.
    kept = tmp_path / "kept.cpt"
    assert _run(src, kept, [{"op": "set_cell", "coord": "A1", "ds_col": "ds1.amount"}], cfg)["ok"]
    with pytest.raises(ValueError, match="D002"):
        _run(src, out, [{"op": "set_cell", "coord": "A1", "ds_col": "ds2.key"}], cfg)
    assert not out.exists() and src.read_bytes() == before


def test_text_does_not_authorize_erasing_a_formula_and_its_extensions(tmp_path, cfg):
    src, out = _template(tmp_path / "source.cpt"), tmp_path / "no.cpt"
    root = parse_xml(src.read_bytes())
    XML.SubElement(root.find(".//C[@c='1']/O"), "Extension", ref="A1")
    src.write_bytes(dump_xml(root))
    result = _run(src, out, [{"op": "set_cell", "coord": "A1", "aggregation": "min"},
                             {"op": "set_cell", "coord": "B1", "text": "not a formula"}], cfg)
    assert result.get("code") == "V001" and not out.exists()
    assert {"formula", "formula_extensions"} <= {d["field"] for d in result["changed_outside_request"]}
