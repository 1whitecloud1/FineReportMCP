import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import com.fr.stable.xml.XMLableReader;
import com.fr.stable.xml.XMLReadable;
import com.fr.base.headerfooter.HFElementXMLUtils;
import com.fr.base.headerfooter.TextHFElement;
import com.fr.base.iofile.attr.WatermarkAttr;
import com.fr.page.stable.PaperSetting;
import com.fr.report.cell.cellattr.core.group.DSColumn;
import com.fr.data.condition.CommonCondition;
import com.fr.form.ui.ElementCaseEditor;

/** Test isolated codecs only. This does not initialize a platform, license service or printer. */
public class CheckNativeDelivery extends CheckNativeStructure {
    static String source(String name) throws Exception {
        return new String(Files.readAllBytes(Paths.get(name)),StandardCharsets.UTF_8);
    }
    public static void main(String[] args) throws Exception {
        initialize();
        PaperSetting p=read("paper",new PaperSetting());
        check(p.getOrientation()==1 && p.getPaperSize().getWidth().toFU()==30240000L,"A4 landscape");
        check(p.getMargin().getLeft().toFU()==1440000L,"left 10 mm");
        System.out.println("OK PaperSetting: A4 landscape, 10 mm");
        for(String label:new String[]{"Header","Footer"}) {
            XMLableReader reader=XMLableReader.createXMLableReader(new java.io.StringReader(source(label+".xml")));
            try {
                reader.setXmlVersionByString("20211223");
                TextHFElement text=(TextHFElement)HFElementXMLUtils.readXML(reader);
                check((label+" sample").equals(text.getText()),label+" text");
                System.out.println("OK "+label+" TextHFElement");
            } finally {reader.close();}
        }
        WatermarkAttr mark=read("water",new WatermarkAttr());
        check(mark.isValid() && "Review".equals(mark.getText()),"watermark content");
        System.out.println("OK WatermarkAttr text + enabled");
        com.fr.json.JSONObject store=new com.fr.json.JSONObject(source("events.json"));
        com.fr.json.JSONArray widgets=store.getJSONArray("stories").getJSONObject(0).getJSONArray("widgets");
        com.fr.json.JSONObject event=widgets.getJSONObject(1).getJSONArray("widgetEvents").getJSONObject(0)
                                    .getJSONArray("events").getJSONObject(0);
        com.fr.json.JSONObject body=event.getJSONArray("actions").getJSONObject(0).getJSONObject("body");
        check("CLICK".equals(event.getString("trigger")),"click");
        check(widgets.getJSONObject(0).getString("id").equals(body.getJSONArray("widgets").getString(0)),"target id");
        check("region".equals(body.getJSONArray("parameters").getJSONObject(0).getString("name")),"mapping");
        System.out.println("OK FineReport JSON: CLICK, target and parameter");
        if("kpi".equals(args[0])) {
            Class<?> type=Class.forName("com.fr.plugin.wysiwyg.report.DuchampElementCaseWidget");
            Object config=read("detail",(XMLReadable)type.getConstructor().newInstance());
            ElementCaseEditor editor=(ElementCaseEditor)type.getMethod("getEditor").invoke(config);
            Object ec=editor.getElementCase();
            for(int col=0;col<2;col++) {
                Object cell=ec.getClass().getMethod("getTemplateCellElement",int.class,int.class).invoke(ec,col,1);
                DSColumn field=(DSColumn)cell.getClass().getMethod("getValue").invoke(cell);
                check("sales".equals(field.getDSName()),"dataset");
                check((col==0?"area":"amount").equals(field.getColumnName()),"field");
                CommonCondition condition=(CommonCondition)field.getCondition();
                com.fr.base.Parameter param=(com.fr.base.Parameter)condition.getCompare().getValue();
                check("region".equals(param.getName()),"filter");
            }
            System.out.println("OK native .ec: two projected columns with filter parameters");
        } else {
            System.out.println("native .ec not_verified: no unique vendor widget jar");
        }
        System.out.println("Full page rendering, interactive click and printer: not_verified");
    }
}