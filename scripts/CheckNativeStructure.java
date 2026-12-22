import java.io.StringReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import com.fr.stable.xml.XMLReadable;
import com.fr.stable.xml.XMLableReader;
import com.fr.form.ui.*;
import com.fr.form.main.parameter.FormParameterUI;
import com.fr.main.impl.WorkBook;
import com.fr.chart.chartattr.ChartCollection;
import com.fr.plugin.chart.vanchart.VanChart;
import com.fr.chart.chartdata.MoreNameCDDefinition;
import com.fr.report.worksheet.WorkSheet;

public class CheckNativeStructure {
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
    static void initialize() throws Exception {
        // ReportSettings.readAttr sets orientation before parsing the PaperSetting child.
        com.fr.stable.bridge.StableFactory.registerXMLDescription(
            com.fr.page.PaperSettingProvider.XML_TAG, new com.fr.page.stable.PaperSetting());
        com.fr.stable.bridge.StableFactory.registerMarkedClass(
            com.fr.page.PaperSettingProvider.XML_TAG, com.fr.page.stable.PaperSetting.class);
        com.fr.stable.bridge.StableFactory.registerXMLDescription(
            com.fr.page.ReportPageAttrProvider.XML_TAG, new com.fr.page.stable.ReportPageAttr());
        com.fr.stable.bridge.StableFactory.registerXMLDescription(
            com.fr.base.mobile.ElementCaseMobileAttrProvider.XML_TAG, new com.fr.report.mobile.ElementCaseMobileAttr());
        com.fr.stable.script.CalculatorProviderContext.registerCalculatorProvider(com.fr.script.Calculator.createCalculator());
        com.fr.stable.bridge.StableFactory.registerXMLDescription(com.fr.stable.FormulaProvider.XML_TAG, new com.fr.base.Formula());
        com.fr.general.xml.GeneralXMLTools.Object_Tokenizer = new com.fr.xml.ReportXMLUtils.ReportObjectTokenizer();
        com.fr.stable.bridge.StableFactory.registerXMLDescription("Parameter", new com.fr.base.Parameter());
        com.fr.stable.bridge.StableFactory.registerXMLDescription("JavaScript", new com.fr.js.JavaScriptImpl());
        com.fr.stable.bridge.StableFactory.registerMarkedClass(com.fr.base.parameter.ParameterUI.FORM_XML_TAG,FormParameterUI.class);
        // No running server/plugin registry. Load XML classes only from local vendor jars on this JVM's classpath.
        Class<?> embedType=com.fr.plugin.beforeload.embed.PluginEmbedManager.class;
        Object registry=java.lang.reflect.Proxy.newProxyInstance(embedType.getClassLoader(),
            new Class<?>[]{embedType},(self,method,params)->{
                if ("matchClassName".equals(method.getName())) return null;
                if ("isPluginEmbedByPluginId".equals(method.getName())) return false;
                throw new UnsupportedOperationException(method.getName());
            });
        Class<?> bridgeType=com.fr.plugin.manage.PluginBridge.class;
        com.fr.plugin.manage.PluginManager.registerBridge((com.fr.plugin.manage.PluginBridge)
            java.lang.reflect.Proxy.newProxyInstance(bridgeType.getClassLoader(),
            new Class<?>[]{bridgeType},(self,method,params)->{
                if ("getPluginEmbedManager".equals(method.getName())) return registry;
                if ("hasStarted".equals(method.getName()) || "isLoadByPlugin".equals(method.getName())) return false;
                if ("getContexts".equals(method.getName())) return java.util.Collections.emptyList();
                if ("getContext".equals(method.getName())) return null;
                throw new UnsupportedOperationException(method.getName());
            }));
        com.fr.stable.bridge.StableFactory.registerXMLDescription(com.fr.base.chart.BaseChartCollection.XML_TAG,new ChartCollection());
        com.fr.stable.bridge.StableFactory.registerMarkedClass(com.fr.form.FormElementCaseProvider.XML_TAG,
            com.fr.report.worksheet.FormElementCase.class);
        com.fr.stable.bridge.StableFactory.registerXMLDescription(com.fr.form.FormElementCaseProvider.XML_TAG,
            new com.fr.report.worksheet.FormElementCase());
    }
    public static void main(String[] args) throws Exception {
        initialize();
        WorkBook book=read("panel.cpt",new WorkBook());
        check(book.getReportCount()==1,"sheet count");
        check(book.getReportParameterAttr().getParameters().length==3,"template parameter count");
        FormParameterUI ui=(FormParameterUI)book.getReportParameterAttr().getParameterUI();
        String[] names={"txt","num","day","multi","drop","view","radio","check","group","buttons","province","city","district"};
        for(String name:names){
            Widget w=ui.getWidgetByName(name);
            check(w!=null,"missing "+name);
            System.out.println("OK "+name+" "+w.getClass().getSimpleName());
        }
        for(String n:new String[]{"province","city","district"}){
            ComboBox box=(ComboBox)ui.getWidgetByName(n);
            check(box.getDictionary() instanceof com.fr.data.impl.TableDataDictionary,"dictionary "+n);
            check(box.getWidgetValue()!=null,"default "+n);
        }
        check(!((TextEditor)ui.getWidgetByName("txt")).isAllowBlank(),"required text");
        check(((NumberEditor)ui.getWidgetByName("num")).getWidgetValue()!=null,"number default");
        check(((RadioGroup)ui.getWidgetByName("group")).getColumnsInRow()==3,"button columns");
        System.out.println("OK native panel, 13 widgets, 3 linked dictionaries");
        book=read("sheets.cpt",new WorkBook());
        check(book.getReportCount()==2,"copied sheets");
        check("Detail".equals(book.getReportName(0)) && "Renamed".equals(book.getReportName(1)),"sheet names");
        for (int i=0;i<2;++i) {
            WorkSheet sheet=(WorkSheet)book.getReport(i);
            check("A".equals(sheet.getTemplateCellElement(1,0).getValue()),"shifted B1");
        }
        System.out.println("OK native sheet copy/rename/reorder, B1 after insert");
        for(int i=0;i<2;++i) {
            ChartCollection cc=read("chart"+i,new ChartCollection());
            check(cc.getChartCount()==1,"FVS chart count");
            VanChart chart=cc.getChart(0,VanChart.class);
            check(chart!=null && chart.getPlot()!=null,"FVS chart plot");
            check("Native chart".equals(chart.getTitle().getTextObject()),"FVS chart title");
            check(cc.getDataSetNames().contains("sales"),"FVS chart source");
            MoreNameCDDefinition data=(MoreNameCDDefinition)chart.getFilterDefinition();
            check("area".equals(data.getCategoryName()),"FVS chart category");
            check("amount".equals(data.getChartSummaryColumn()[0].getName()),"FVS chart value");
        }
        System.out.println("OK native FVS embedded .chart x 2, original and copy");
        if (args.length>0 && args[0].equals("kpi")) {
            Class<?> type=Class.forName("com.fr.plugin.wysiwyg.chart.kpi.KPIElectronChart");
            for (int i=0;i<2;++i) {
                ChartCollection cc=read("kpi"+i,new ChartCollection());
                check(cc.getChartCount()==1,"KPI count");
                Object card=cc.getClass().getMethod("getChart",int.class,Class.class).invoke(cc,0,type);
                check(type.isInstance(card),"KPI native class");
                com.fr.chartx.data.DataSetDefinition def=(com.fr.chartx.data.DataSetDefinition)
                    type.getMethod("getChartDataDefinition").invoke(card);
                check("sales".equals(def.getNameTableData().getName()),"KPI dataset");
                Object fields=def.getColumnFieldCollection();
                Object display=fields.getClass().getMethod("getDisplay").invoke(fields);
                Object value=fields.getClass().getMethod("getValue").invoke(fields);
                check("area".equals(display.getClass().getMethod("getFieldName").invoke(display)),"KPI label");
                check("amount".equals(value.getClass().getMethod("getFieldName").invoke(value)),"KPI value");
            }
            System.out.println("OK native KPI2 x 2, original and copy");
            Class<?> tableType=Class.forName("com.fr.plugin.wysiwyg.report.DuchampElementCaseWidget");
            for(int i=0;i<2;++i) {
                Object config=read("table"+i,(XMLReadable)tableType.getConstructor().newInstance());
                ElementCaseEditor editor=(ElementCaseEditor)tableType.getMethod("getEditor").invoke(config);
                check(editor!=null && editor.getElementCase()!=null,"native table content");
                Object ec=editor.getElementCase();
                Object a=ec.getClass().getMethod("getTemplateCellElement",int.class,int.class).invoke(ec,0,1);
                Object b=ec.getClass().getMethod("getTemplateCellElement",int.class,int.class).invoke(ec,1,1);
                check("East".equals(a.getClass().getMethod("getValue").invoke(a)),"table label");
                check(((Number)b.getClass().getMethod("getValue").invoke(b)).intValue()==42,"table number");
            }
            System.out.println("OK native FVS .ec data x 2, original and copy");
            // The full Duchamp loader requires an initialized platform configuration service.
            // Do not start or impersonate that service. Independently compare both stores here.
            javax.xml.parsers.DocumentBuilderFactory factory=javax.xml.parsers.DocumentBuilderFactory.newInstance();
            factory.setFeature("http://apache.org/xml/features/disallow-doctype-decl",true);
            factory.setExpandEntityReferences(false);
            org.w3c.dom.Element root=factory.newDocumentBuilder().parse("editor.xml").getDocumentElement();
            check("Duchamp".equals(root.getNodeName()),"editor root");
            org.w3c.dom.NodeList attr=root.getElementsByTagName("DuchampTemplateAttr");
            check(attr.getLength()==1,"DuchampTemplateAttr");
            String xmlStore=((org.w3c.dom.Element)attr.item(0)).getAttribute("store");
            String jsonStore=new String(Files.readAllBytes(Paths.get("store.json")),StandardCharsets.UTF_8);
            check(xmlStore.equals(jsonStore),"identical editor and JSON payload");
            com.fr.json.JSONObject store=new com.fr.json.JSONObject(xmlStore);
            check(store!=null && store.getJSONArray("stories").length()==2,"two stories");
            for(int i=0;i<2;++i) {
                com.fr.json.JSONObject story=store.getJSONArray("stories").getJSONObject(i);
                check(story.getJSONArray("widgets").length()==3,"chart, KPI and table");
            }
            System.out.println("OK JAXP editor.tpl + FineReport JSON: 2 stories and 6 widgets");
            System.out.println("Duchamp platform load and preview: not_verified (offline)");
        } else {
            System.out.println("KPI and FVS widget native readers not_verified: no unique vendor jar");
        }
    }
}
