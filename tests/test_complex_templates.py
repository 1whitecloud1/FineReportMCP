"""Complex CPT/FRM/file imports, all fixtures isolated, no real preview or data execution."""
from hashlib import sha256
from pathlib import Path

from lxml import etree as XML
import pytest

from finereport_mcp import print_tools, sheet_tools
from finereport_mcp.storage import parse_xml
from finereport_mcp.tabular import read_rows


def put(home, name, data):
    with (home / name).open("xb") as f:
        f.write(data.encode() if isinstance(data, str) else data)
    return name


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name in ("FR_HOME", "FR_REPORTLETS_DIR", "FR_EXCEL_DIR"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("FR_MCP_ENV_FILE", str(tmp_path / "unused"))
    monkeypatch.setenv("FR_BASE_URL", "offline://not-authorized")
    put(tmp_path, "base.cpt", '<WorkBook><TableDataMap/><Report name="S"><ReportPageAttr>'
        '<HR/><FR/><HC/><FC/><UPFCR ROW="true"/><Extra key="preserve"/></ReportPageAttr>'
        '<CellElementList><C c="0" r="0"><O>A</O></C></CellElementList></Report></WorkBook>')
    return tmp_path


def saved(result):
    assert result["ok"] and result["output_viewlet"] and result["validation"]["passed"], result
    return result["output_viewlet"]


def test_print_pagination_native_elements_and_protection(home):
    from finereport_mcp import layouts as t
    src = saved(print_tools.fr_set_header_footer("base.cpt", footer=dict(left="Review")))
    initial = (home / src).read_bytes()
    assert t.fr_set_page_numbers(src)["mode"] == "empty"
    page = saved(t.fr_set_page_numbers(src, "current_total"))
    assert t.fr_set_page_numbers(page)["mode"] == "current_total"
    assert not t.fr_set_page_numbers(page, "current", position="left", output_viewlet="unsafe.cpt")["ok"]
    assert not print_tools.fr_set_header_footer(page, footer=dict(right="overwrite"))["ok"]
    assert not (home / "unsafe.cpt").exists()
    bounds = dict(header_rows=[1, 2], footer_rows=[12, 13], header_columns=[1, 1])
    change = t.fr_manage_pagination(page, bounds, dry_run=True, output_viewlet="final.cpt")
    assert change["ok"] and not (home / "final.cpt").exists()
    path = saved(t.fr_manage_pagination(page, bounds, output_viewlet="final.cpt"))
    assert t.fr_manage_pagination(path)["ranges"]["header_rows"] == [1, 2]
    root = parse_xml((home / path).read_bytes())
    assert root.find(".//UPFCR").get("ROW") == "true" and root.find(".//Extra").get("key") == "preserve"
    assert root.find(".//Footer/LeftList/HFElement/FRFont").tail == "Review"
    assert (home / src).read_bytes() == initial
    for bad in ({"header_rows": [True, 2]}, {"header_columns": [4, 1]}, {"footer_rows": [2, 5]},
                {"extra": [1, 2]}, {"header_rows": [1, 20000000]}):
        assert not t.fr_manage_pagination(path, bad, output_viewlet="unsafe.cpt")["ok"]
    assert not (home / "unsafe.cpt").exists()


def test_mobile_order_uses_existing_nodes_only_and_desktop_stays_intact(home):
    from finereport_mcp import layouts as t
    from finereport_mcp.param_tools import fr_add_param_widget
    src = saved(fr_add_param_widget("base.cpt", "city", "text"))
    src = saved(fr_add_param_widget(src, "area", "text"))
    src = saved(print_tools.fr_set_print_settings(src, paper="A4", orientation="landscape"))
    before = parse_xml((home / src).read_bytes())
    order = t.fr_manage_mobile_layout(src)["widget_order"]
    assert {"city", "area", "formSubmit0"} <= set(order)
    options = dict(canvas=True, horizontal=1, vertical=2, zoom=False)
    path = saved(t.fr_manage_mobile_layout(src, options, order[::-1]))
    info = t.fr_manage_mobile_layout(path)
    assert info["widget_order"] == order[::-1]
    assert info["settings"]["canvas"] and not info["settings"]["zoom"]
    after = parse_xml((home / path).read_bytes())
    for root in (after, before):
        for key in ("ElementCaseMobileAttr", "ReportParameterAttr/ParameterUI/Layout/MobileWidgetList"):
            for node in root.findall(key):
                node.getparent().remove(node)
    assert XML.tostring(before) == XML.tostring(after)
    assert print_tools.fr_set_print_settings(path)["settings"]["orientation"] == "landscape"
    for bad in (["area", "area"], ["absent"], order[1:]):
        assert not t.fr_manage_mobile_layout(src, options, bad, output_viewlet="unsafe.cpt")["ok"]
    for bad in (dict(canvas="true"), dict(horizontal=7), {"desktop": False}):
        assert not t.fr_manage_mobile_layout(src, bad, output_viewlet="unsafe.cpt")["ok"]
    assert not (home / "unsafe.cpt").exists()


def report(target=None, binding="", params=""):
    linked = (f'<C c="1" r="0"><O t="SubReport"><packee class="com.fr.main.impl.LinkWorkBookTemplate">'
              f'<Path>{target}</Path></packee><KVS>{binding}</KVS></O></C>') if target else ""
    return ('<WorkBook><Report name="S"><CellElementList><C c="0" r="0"><O>1</O></C>' +
            linked + '</CellElementList></Report><ReportParameterAttr>' + params + '</ReportParameterAttr></WorkBook>')


@pytest.mark.parametrize("child,expected", [
    (None, "missing_subreport"), (report("main.cpt"), "recursive_reference"),
    (report("deep.cpt"), "recursive_reference"),
    (report(params='<Parameter><Attributes name="key" required="true"/></Parameter>'), "missing_required_parameter")
])
def test_recursive_missing_or_param_rejected_before_save(home, child, expected):
    from finereport_mcp import layouts as t
    put(home, "main.cpt", report("child.cpt"))
    put(home, "deep.cpt", report("child.cpt"))
    if child:
        put(home, "child.cpt", child)
    state = t.fr_inspect_subreports("main.cpt")
    assert not state["ok"] and state["diagnostic"]["reason"] == expected, state
    result = sheet_tools.fr_set_subreport("main.cpt", "B1", target="child.cpt", output_viewlet="unsafe.cpt")
    assert not result["ok"] and not (home / "unsafe.cpt").exists()


def test_recursive_dependencies_verified_after_validation(home, monkeypatch):
    from finereport_mcp import layouts as t, cpt_changes as changes
    put(home, "main.cpt", report("child.cpt"))
    put(home, "child.cpt", report("deep.cpt", params='<Parameter><Attributes name="k"/></Parameter>'))
    put(home, "deep.cpt", report())
    assert len(t.fr_inspect_subreports("main.cpt")["edges"]) == 2
    original = changes._validate_candidate
    def conflict(*a, **kw):
        result = original(*a, **kw)
        (home / "deep.cpt").write_bytes(report().replace(">1<", ">9<").encode())
        return result
    monkeypatch.setattr(changes, "_validate_candidate", conflict)
    result = sheet_tools.fr_set_subreport("main.cpt", "B1", parameters={"k": {"cell":"A1"}},
                                          output_viewlet="unsafe.cpt")
    assert result["code"] == "P002" and not (home / "unsafe.cpt").exists(), result


def test_aggregate_block_lookup_after_copy(home):
    from finereport_mcp import layouts as t
    src = put(home, "poly.cpt", '<WorkBook><Report name="P" class="com.fr.report.poly.PolyWorkSheet">'
              '<Block class="com.fr.report.poly.PolyECBlock"><CellElementList/><PECBAttr blockName="b" '
              'x="0" y="0" width="20" height="20"/></Block></Report></WorkBook>')
    out = saved(sheet_tools.fr_manage_report_blocks(src, "P", "copy", block="b", name="copy",
                bounds=dict(x=20, y=0, width=20, height=20)))
    assert t.fr_locate_report_block(out, "P", 20, 10)["matches"][0]["bounds"]["blockName"] == "copy"
    assert t.fr_locate_report_block(out, "P", 40, 0)["matches"] == []


@pytest.mark.parametrize("name,options,raw", [
    ("报价.csv", {}, '编码,说明\n001,"a,b"\n002,"two\nlines"\n'.encode("utf-8-sig")),
    ("报价.txt", dict(encoding="gb18030"), "编码\t说明\n001\t华东\n002\t华北\n".encode("gb18030")),
    ("报价.xml", dict(row_path="data/row"), b'<records><data><row><id>001</id><value>x</value></row>'
      b'<row><value>y</value><id>002</id></row></data></records>'),
])
def test_probe_and_import_use_exact_snapshot(home, name, options, raw):
    from finereport_mcp import file_datasets as t
    put(home, name, raw)
    info = t.fr_probe_file_dataset(name, options)
    assert info["ok"] and info["row_count"] == 2 and info["file_sha256"] == sha256(raw).hexdigest(), info
    dry = t.fr_import_file_dataset("base.cpt", "sales", name, options, output_viewlet="file.cpt", dry_run=True)
    assert dry["ok"] and not (home / "file.cpt").exists()
    result = t.fr_import_file_dataset("base.cpt", "sales", name, options, output_viewlet="file.cpt",
                                      expected_file_sha256=info["file_sha256"])
    path = saved(result)
    td = parse_xml((home/path).read_bytes()).find("TableDataMap/TableData")
    assert [r[0] for r in read_rows(td)] == ["001", "002"]
    assert not t.fr_import_file_dataset("base.cpt", "sales", name, options, output_viewlet="file.cpt")["ok"]
    assert (home / name).read_bytes() == raw
    assert not t.fr_import_file_dataset("base.cpt","sales",name,options,expected_file_sha256="0"*64)["ok"]


@pytest.mark.parametrize("name,raw", [
    ("dup.csv", b'id,ID\nx,y'), ("blank.csv", b'field,\nx,y'), ("uneven.csv", b'id,value\nx'),
    ("broken.txt", b'key\tamount\nx\t"a'), ("nested.xml", b'<data><row><field><b/></field></row></data>'),
    ("bad.xml", b'<!DOCTYPE data><data/>'), ("blank.txt", b''),
])
def test_bad_file_never_creates_output(home, name, raw):
    from finereport_mcp import file_datasets as t
    put(home, name, raw)
    assert not t.fr_probe_file_dataset(name)["ok"]
    assert not t.fr_import_file_dataset("base.cpt", "test", name, output_viewlet="unsafe.cpt")["ok"]
    assert not (home / "unsafe.cpt").exists()


def test_named_excel_sheet_and_link_boundaries(home):
    from finereport_mcp import file_datasets as t
    from openpyxl import Workbook
    doc = Workbook()
    doc.active.append(["A", "B"])
    doc.active.append([1, 2])
    for title, headers in [("明细", ["code", "amount"]), ("重复", ["A", "a"]), ("空", ["A", None])]:
        sheet = doc.create_sheet(title)
        sheet.append(headers)
        sheet.append(["001", 2])
    doc.save(home/"test.xlsx")
    info = t.fr_probe_file_dataset("test.xlsx", {"sheet":"明细"})
    assert info["columns"] == ["code","amount"] and info["native_link"] == "first_sheet_only"
    assert info["sheets"] == ["Sheet","明细","重复","空"]
    for sheet in ("重复", "空", "缺失"):
        assert not t.fr_probe_file_dataset("test.xlsx", {"sheet":sheet})["ok"]
    assert not t.fr_probe_file_dataset("../test.xlsx")["ok"]
    assert not t.fr_probe_file_dataset("test.xlsx", {"header":"false"})["ok"]
    out = saved(t.fr_import_file_dataset("base.cpt", "Sales", "test.xlsx", {"sheet":"明细"}))
    td = parse_xml((home/out).read_bytes()).find("TableDataMap/TableData")
    assert read_rows(td) == [["001", "2"]]


def test_frm_read_only_audit_and_migration_are_not_live_verification(home):
    from finereport_mcp import history_tools as t
    from finereport_mcp.fvs_io import blank
    frm = (Path(__file__).parent / "fixtures/sample.frm").read_bytes()
    put(home, "legacy.frm", frm)
    put(home, "converted.fvs", blank("Demo", 800, 600, "New Page").raw)
    before = {x.name: x.read_bytes() for x in home.iterdir()}
    audit = t.fr_audit_frm("legacy.frm")
    assert audit["ok"] and audit["sql"]["checked"] == 1 and audit["js"]["checked"] >= 1, audit
    assert "region" in audit["widgets"] and "SELECT region" not in repr(audit) and "_g()" not in repr(audit)
    compare = t.fr_diff_frm_to_fvs("legacy.frm", "converted.fvs")
    assert compare["ok"] and compare["preview"] == "not_verified"
    assert "region" in compare["differences"]["widgets"]["removed"]
    assert set(compare["differences"]) == {"pages", "widgets", "parameters", "events"}
    assert {x.name: x.read_bytes() for x in home.iterdir()} == before


def test_frm_gate_checks_do_not_echo_scripts(home):
    from finereport_mcp import history_tools as t
    bad = (Path(__file__).parent / "fixtures/sample.frm").read_text("utf-8")
    bad = bad.replace("SELECT region,", "DELETE FROM demo; SELECT region,")
    put(home, "bad.frm", bad)
    result = t.fr_audit_frm("bad.frm")
    assert not result["ok"] and not result["sql"]["passed"] and "DELETE FROM" not in repr(result)
