import java.io.StringReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import com.fr.chart.chartattr.ChartCollection;
import com.fr.chart.chartdata.MoreNameCDDefinition;
import com.fr.plugin.chart.vanchart.VanChart;
import com.fr.plugin.chart.column.VanChartColumnPlot;
import com.fr.plugin.chart.PiePlot4VanChart;
import com.fr.plugin.chart.attr.plot.VanChartRectanglePlot;
import com.fr.plugin.chart.custom.VanChartCustomPlot;
import com.fr.stable.xml.XMLReadable;
import com.fr.stable.xml.XMLableReader;

/** Headless reader for synthetic CPTs. No DB, submission or web preview. */
public class CheckNativeConfig {
    static void check(boolean condition, String name) {
        if (!condition) throw new AssertionError(name);
    }
    static <T extends XMLReadable> T read(String name, T target) throws Exception {
        String data = new String(Files.readAllBytes(Paths.get(name.endsWith(".cpt")?name:name+".xml")), StandardCharsets.UTF_8);
        XMLableReader reader = XMLableReader.createXMLableReader(new StringReader(data));
        try {
            reader.setXmlVersionByString("20211223");
            reader.readXMLObject(target);
            return target;
        } finally { reader.close(); }
    }
    static void chart(String name, String expectedPlot) throws Exception {
        ChartCollection collection = read(name,new ChartCollection());
        check(collection.getChartCount()==1,name+" chart count");
        verify(name,expectedPlot,collection);
        com.fr.main.impl.WorkBook book = read(name+".cpt",new com.fr.main.impl.WorkBook());
        check(book.getReportCount()==1,name+" workbook report count");
        com.fr.report.worksheet.WorkSheet sheet = (com.fr.report.worksheet.WorkSheet)book.getReport(0);
        ChartCollection actual=(ChartCollection)sheet.getTemplateCellElement(1,2).getValue();
        verify(name,expectedPlot,actual);
        System.out.println("OK workbook "+name);
    }
    static void verify(String name, String expectedPlot, ChartCollection collection) {
        check(collection.getChartCount()==1,name+" chart count");
        VanChart chart = collection.getChart(0,VanChart.class);
        check(chart!=null && chart.getPlot()!=null,name+" missing native plot");
        String type=chart.getPlot().getClass().getSimpleName();
        check(type.equals(expectedPlot),name+" actual plot "+type);
        check(("Native "+name).equals(chart.getTitle().getTextObject()),name+" title");
        check(collection.getDataSetNames().contains("sales"),name+" dataset");
        if(name.equals("combo")){
            check(((VanChartCustomPlot)chart.getPlot()).getCustomPlotList().size()==2,name+" layers");
        } else {
            MoreNameCDDefinition def=(MoreNameCDDefinition)chart.getFilterDefinition();
            check("area".equals(def.getCategoryName()),name+" category");
            check("amount".equals(def.getChartSummaryColumn()[0].getName()),name+" value");
        }
        if(name.equals("column")||name.equals("bar"))
            check(((VanChartColumnPlot)chart.getPlot()).isBar()==name.equals("bar"),name+" orientation");
        if(name.equals("pie")||name.equals("doughnut"))
            check((((PiePlot4VanChart)chart.getPlot()).getInnerRadiusPercent()>0)==name.equals("doughnut"),name+" hole");
        if(name.equals("dual_axis"))
            check(((VanChartRectanglePlot)chart.getPlot()).getYAxisList().size()==2,name+" axes");
        System.out.println("OK "+name+" "+type+" sales");
    }
    static com.fr.report.worksheet.WorkSheet sheet(String name, int index) throws Exception {
        com.fr.main.impl.WorkBook book=read(name+".cpt",new com.fr.main.impl.WorkBook());
        return (com.fr.report.worksheet.WorkSheet)book.getReport(index);
    }
    static void formula(Object f, String value) {
        check(f instanceof com.fr.base.BaseFormula, "native formula "+value+" actual: "+f);
        check(value.equals(((com.fr.base.BaseFormula)f).getPureContent()), "formula text "+value+" actual: "+f);
    }
    static void sources() throws Exception {
        ChartCollection obj=(ChartCollection)sheet("single",0).getTemplateCellElement(1,2).getValue();
        com.fr.chart.chartdata.OneValueCDDefinition single=(com.fr.chart.chartdata.OneValueCDDefinition)
                obj.getChart(0,VanChart.class).getFilterDefinition();
        check("area".equals(single.getCategoryName()) && "cost".equals(single.getSeriesColumnName()) &&
              "amount".equals(single.getValueColumnName()), "category/series/value");
        check("AverageFunction".equals(single.getDataFunction().getClass().getSimpleName()),"aggregation");
        obj=(ChartCollection)sheet("by-cell",0).getTemplateCellElement(1,2).getValue();
        com.fr.chart.chartdata.NormalReportDataDefinition refs=(com.fr.chart.chartdata.NormalReportDataDefinition)
                obj.getChart(0,VanChart.class).getFilterDefinition();
        check(refs.size()==1,"cell series count");
        formula(refs.getCategoryName(),"A1");
        formula(((com.fr.chart.chartdata.SeriesDefinition)refs.get(0)).getValue(),"B1");
        System.out.println("OK sources: series, aggregation, cell formulas");
    }
    static com.fr.report.write.ReportWriteAttr attr(String file, int index) throws Exception {
        com.fr.report.write.ReportWriteAttr attr=sheet(file,index).getAttributeTarget(com.fr.report.write.ReportWriteAttr.XML_TAG);
        check(attr!=null, "missing ReportWriteAttr "+file+" "+index);
        return attr;
    }
    static void writeback() throws Exception {
        com.fr.report.write.ReportWriteAttr attr = read("writeback",new com.fr.report.write.ReportWriteAttr());
        check(attr.getSubmitVisitorCount()==4,"submitter count");
        attr=attr("event",0);
        check(attr.getSubmitVisitorCount()==4,"workbook submitter count");
        String[] modes={"InsertConfig","UpdateConfig","DeleteConfig","IntelliDMLConfig"};
        for (int i=0;i<modes.length;++i) {
            com.fr.report.write.BuiltInSQLSubmiter sub=(com.fr.report.write.BuiltInSQLSubmiter)attr.getSubmitVisitor(i);
            com.fr.write.config.DMLConfig cfg=sub.getDmlConfig();
            check(cfg.getClass().getSimpleName().equals(modes[i]), "DML mode "+i);
            check("Demo".equals(sub.getDBName()) && "orders".equals(cfg.getTable().getName()), "target");
            check(cfg.getColumnConfigCount()==2 && cfg.getColumnConfig(0).isKey(), "mapping and key");
            check("id".equals(cfg.getColumnConfig(0).getColumnName()),"field");
            com.fr.stable.ColumnRow ref=(com.fr.stable.ColumnRow)cfg.getColumnConfig(0).getColumnValue();
            check(ref.getColumn()==1 && ref.getRow()==0,"B1");
            if(i==0) check(cfg.getSubmitJobCount()==1 && "after".equals(cfg.getNameSubmitJob(0).getName()),"event");
        }
        check(attr.getVerifierCount()==1,"validator count");
        com.fr.report.write.ValueVerifier v=(com.fr.report.write.ValueVerifier)attr.getVerifier(0);
        check(v.getVerifyItemsCount()==1 && "Positive only".equals(v.getVerifyItem(0).getMessage()),"validation");
        formula(v.getVerifyItem(0).getFormula(),"B1>0");
        com.fr.report.write.BuiltInSQLSubmiter detail=(com.fr.report.write.BuiltInSQLSubmiter)
            attr("relation",1).getSubmitVisitor(0);
        formula(detail.getDmlConfig().getColumnConfig(0).getColumnValue(),"test!B1");
        formula(detail.getDmlConfig().getColumnConfig(1).getColumnValue(),"$area");
        System.out.println("OK writeback: 4 modes, targets, mappings, keys, event, validator; no submit");
    }
    public static void main(String[] args) {
        try {
            com.fr.stable.script.CalculatorProviderContext.registerCalculatorProvider(com.fr.script.Calculator.createCalculator());
            com.fr.stable.bridge.StableFactory.registerXMLDescription(com.fr.stable.FormulaProvider.XML_TAG, new com.fr.base.Formula());
            com.fr.general.xml.GeneralXMLTools.Object_Tokenizer = new com.fr.xml.ReportXMLUtils.ReportObjectTokenizer();
            com.fr.stable.bridge.StableFactory.registerXMLDescription(com.fr.base.chart.BaseChartCollection.XML_TAG, new ChartCollection());
            com.fr.report.extension.AttributeTargetPool.registerAttributeTarget(
                com.fr.report.write.ReportWriteAttr.XML_TAG, com.fr.report.write.ReportWriteAttr.class);
            chart("column","VanChartColumnPlot");
            chart("bar","VanChartColumnPlot");
            chart("line","VanChartLinePlot");
            chart("area","VanChartAreaPlot");
            chart("pie","PiePlot4VanChart");
            chart("doughnut","PiePlot4VanChart");
            chart("combo","VanChartCustomPlot");
            chart("dual_axis","VanChartLinePlot");
            chart("gauge","VanChartGaugePlot");
            chart("radar","VanChartRadarPlot");
            sources();
            writeback();
            System.exit(0);
        } catch(Throwable t) {
            t.printStackTrace();
            System.exit(1);
        }
    }
}
