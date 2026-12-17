"""Native readback, not a platform call and not a mobile preview."""
from verify_native_structure import run_reader
from finereport_mcp import layouts, param_tools, sheet_tools, file_datasets
from finereport_mcp.storage import parse_xml, dump_xml


def fixture(folder):
    def output(result):
        assert result["ok"], result
        return result["output_viewlet"]

    def emit(name, data):
        with (folder / name).open("xb") as stream:
            stream.write(data)

    emit("seed.cpt", b'<WorkBook xmlVersion="20211223"><TableDataMap/>'
         b'<Report name="Data" class="com.fr.report.worksheet.WorkSheet">'
         b'<CellElementList><C c="0" r="0"><O>Title</O></C></CellElementList></Report></WorkBook>')
    src = output(param_tools.fr_add_param_widget("seed.cpt", "city", "text"))
    src = output(param_tools.fr_add_param_widget(src, "area", "text"))
    src = output(sheet_tools.fr_set_report_columns(src, dict(direction=1, start=1, end=2, max=3)))
    src = output(layouts.fr_manage_pagination(src, {"header_rows":[1,2], "footer_columns":[9,10]}))
    order = layouts.fr_manage_mobile_layout(src)["widget_order"]
    src = output(layouts.fr_manage_mobile_layout(src, dict(canvas=True, horizontal=1, vertical=2, zoom=False),
                                                order[::-1]))
    emit("data.csv", b"code,quantity\n001,3\n002,5\n")
    path = output(file_datasets.fr_import_file_dataset(src, "sample", "data.csv", {"types":{"quantity":"int"}},
                                                        output_viewlet="final.cpt"))
    with_footer = output(layouts.fr_set_page_numbers(path, "current_total", output_viewlet="with_footer.cpt"))
    root = parse_xml((folder / with_footer).read_bytes())
    items = root.findall("Report/ReportAttrSet/Footer/RightList/HFElement")
    assert len(items) == 3
    emit("current.xml", dump_xml(items[0]))
    emit("total.xml", dump_xml(items[2]))
    emit("pagination.xml", dump_xml(root.find("Report/ReportPageAttr")))
    emit("columns.xml", dump_xml(root.find("Report/WorkSheetAttr")))
    emit("mobile.xml", dump_xml(root.find("ElementCaseMobileAttr/ElementCaseMobileAttrProvider")))


if __name__ == "__main__":
    run_reader(fixture, "CheckNativeComplex")
