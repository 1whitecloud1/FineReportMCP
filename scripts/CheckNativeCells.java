import java.nio.file.*;
import java.nio.charset.StandardCharsets;
import com.fr.stable.xml.*;
import com.fr.data.impl.*;
import com.fr.form.ui.*;
import com.fr.form.ui.reg.CustomReg;
import com.fr.report.cell.FloatElement;
import com.fr.report.cell.cellattr.*;
import com.fr.report.cell.cellattr.highlight.*;
import com.fr.report.worksheet.WorkSheet;
import com.fr.base.present.*;
import com.fr.js.*;

/** Read only generated XML fragments. No report execution, login, or UI. */
public class CheckNativeCells {
    static int failures;
    interface Test { void run() throws Exception; }
    static void test(String label, Test test) {
        try { test.run(); System.out.println("OK " + label); }
        catch (Throwable t) { failures++; System.err.println("FAIL " + label + " " + t); t.printStackTrace(); }
    }
    static void check(boolean ok, String label) { if (!ok) throw new AssertionError(label); }
    static <T extends XMLReadable> T read(String name, T obj) throws Exception {
        String data = new String(Files.readAllBytes(Paths.get(name + ".xml")), StandardCharsets.UTF_8);
        XMLableReader in = XMLableReader.createXMLableReader(new java.io.StringReader(data));
        try { in.setXmlVersionByString("20211223"); in.readXMLObject(obj); return obj; }
        finally { in.close(); }
    }
    static void widget(String name, Widget w) throws Exception {
        read(name,w);
        check(name.equals(w.getWidgetName()),name + " name");
        if (w instanceof FieldEditor) {
            FieldEditor e = (FieldEditor)w;
            check(!e.isAllowBlank() && "必填".equals(e.getErrorMessage()),name + " required/message: " + e.isAllowBlank()+"/"+e.getErrorMessage());
        }
        if (w instanceof TextEditor) {
            TextEditor e = (TextEditor)w;
            check("^[0-9]{6}$".equals(((CustomReg)e.getRegex()).toRegText()),"regex");
            if (name.equals("text")) check("输入".equals(e.getWaterMark()),"watermark");
        }
        if (w instanceof NumberEditor) {
            NumberEditor n = (NumberEditor)w;
            check(n.getMinValue()==1.5 && n.getMaxValue()==99 && n.getMaxIntegerLength()==4 &&
                  n.getMaxDecimalLength()==2 && !n.isAllowNegative(), "numeric bounds");
        }
        if (w instanceof TreeEditor) {
            TreeEditor t = (TreeEditor)w;
            check(t.getTreeNodeAttr().length == (name.equals("tree") ? 2 : 1), "levels");
            for (TreeNodeAttr a : t.getTreeNodeAttr()) table((TableDataDictionary)a.getDictionary());
            if (name.equals("tree")) check(t.isSelectLeafOnly() && t.isReturnFullPath(),"tree flags");
        } else if (w instanceof DictionaryContainer) {
            com.fr.data.Dictionary d = ((DictionaryContainer)w).getDictionary();
            if (name.equals("combo")) table((TableDataDictionary)d);
            else check("甲".equals(((CustomDictionary)d).getValue(0)),"custom dictionary");
        }
        if (w instanceof MultiFileEditor) check(((MultiFileEditor)w).getMaxLength()==3,"file count");
        if (w instanceof FreeButton) check("按钮".equals(((FreeButton)w).getText()),"button label");
    }
    static void table(TableDataDictionary d) {
        check("ds".equals(((NameTableData)d.getTableData()).getName()) && "id".equals(d.getKeyColumnName())
              && "label".equals(d.getValueColumnName()),"dataset dictionary");
    }
    static void conditions() throws Exception {
        String[] expected = {"0100","1011","0011","0111","1000","1100","0010","1011"};
        for (int i=0; i<expected.length; i++) {
            DefaultHighlight h = read("rule"+i, new DefaultHighlight());
            check(h.actionCount()==5, "action count "+h.actionCount());
            check(((ForegroundHighlightAction)h.getHighlightAction(0)).getForegroundColor().getRGB()==0xff123456, "fg");
            check(((BackgroundHighlightAction)h.getHighlightAction(1)).getBackground()!=null, "bg");
            check(((RowHeightHighlightAction)h.getHighlightAction(2)).getRowHeight().toFU()==20*38100, "height");
            check(((ColWidthHighlightAction)h.getHighlightAction(3)).getColumnWidth().toFU()==0, "hidden column");
            check(((BorderHighlightAction)h.getHighlightAction(4)).getCellBorder().getTopStyle()==1,"border");
            String result = "";
            for (int v=1; v<=4; v++) result += h.getCondition().eval(v,com.fr.script.Calculator.createCalculator()) ? "1" : "0";
            check(expected[i].equals(result),"rule " + i + " actual " + result);
        }
        DefaultHighlight formula = read("rule-formula", new DefaultHighlight());
        check("A1>0".equals(((com.fr.data.condition.FormulaCondition)formula.getCondition()).getFormula()), "condition formula");
        com.fr.general.FRFont font = ((FRFontHighlightAction)formula.getHighlightAction(0)).getFRFont();
        check(font.isBold() && font.isItalic() && font.getForeground().getRGB()==0xff234567, "condition font");
    }
    static void links() throws Exception {
        NameJavaScriptGroup g = read("links",new NameJavaScriptGroup());
        ReportletHyperlink r = (ReportletHyperlink)g.getNameHyperlink(0).getJavaScript();
        check("/base.cpt".equals(r.getReportletPath()) && r.getWidth()==600 && "_dialog".equals(r.getTargetFrame())
            && r.getParameters().length==1, "report link " + r.getReportletPath());
        check("详情".equals(r.getAttr().getTitle()), "report dialog title " + r.getAttr().getTitle());
        WebHyperlink web = (WebHyperlink)g.getNameHyperlink(1).getJavaScript();
        check("https://example.org/".equals(web.getURL()) && "_dialog".equals(web.getTargetFrame())
            && web.getWidth()==750, "web");
        check("var x = [1];".equals(((JavaScriptImpl)g.getNameHyperlink(2).getJavaScript()).getContent()),"JS");
    }
    static void floats() throws Exception {
        FloatElement p = read("photo",new FloatElement());
        check(p.getWidth().getLen()==31*38100 && "photo".equals(p.getName()), "photo geometry");
        java.awt.Image im = (java.awt.Image)p.getValue();
        check(im.getWidth(null)==31 && im.getHeight(null)==17,"image dimensions");
        java.awt.image.BufferedImage b = new java.awt.image.BufferedImage(31,17,java.awt.image.BufferedImage.TYPE_INT_ARGB);
        java.awt.Graphics2D g = b.createGraphics();
        try { g.drawImage(im,0,0,null); } finally { g.dispose(); }
        check(b.getRGB(5,5)==0xff197e4b,"image pixels");
    }
    static void order() throws Exception {
        FloatElement n = read("note", new FloatElement());
        check("中文]文本".equals(n.getValue()),"text " + n.getValue());
        WorkSheet s = new WorkSheet();
        FloatElement p = new FloatElement("photo"); p.setName("photo");
        s.addFloatElement(n); s.addFloatElement(p);
        s.bringFloatElementToFront(n);
        check(s.floatIterator().next()==p,"front last");
        s.sendFloatElementToBack(n);
        check(s.floatIterator().next()==n,"back first");
    }
    public static void main(String[] args) {
        com.fr.stable.script.CalculatorProviderContext.registerCalculatorProvider(com.fr.script.Calculator.createCalculator());
        test("style", () -> {
            String data = new String(Files.readAllBytes(Paths.get("style.xml")), StandardCharsets.UTF_8);
            XMLableReader in = XMLableReader.createXMLableReader(new java.io.StringReader(data));
            try {
                in.setXmlVersionByString("20211223");
                com.fr.base.Style s = com.fr.base.BaseXMLUtils.readFullStyle(in);
                check(s.getFRFont().isItalic() && s.getFRFont().isBold() && s.getFRFont().getUnderline()==1,"font");
                check(s.getFRFont().getForeground().getRGB()==0xff123456,"fg");
                check(s.getBorderBottom()==2 && s.getBorderBottomColor().getRGB()==0xff654321,"border");
                check(s.getFormat() instanceof java.text.SimpleDateFormat,"date format");
            } finally { in.close(); }
        });
        test("conditions", CheckNativeCells::conditions);
        test("links",CheckNativeCells::links);
        test("image",CheckNativeCells::floats);
        test("order",CheckNativeCells::order);
        test("GUI", () -> {
            CellGUIAttr g=read("CellGUIAttr",new CellGUIAttr());
            check(g.isCustomTooltip() && "提示".equals(g.getTooltipText()) && g.isHideTextWhenOverflow()
                  && !g.isPrintZeroValue() && g.getAdjustMode()==1,"GUI flags");
            check(read("CellPageAttr",new CellPageAttr()).isPageBeforeRow(), "page break");
        });
        test("expansion", () -> {
            CellExpandAttr e=read("Expand",new CellExpandAttr());
            check(e.getDirection()==1 && e.getExtendable()==2 && e.getMultipleNumber()==3 && !e.isUpParentDefault()
                  && !e.isLeftParentDefault() && e.getLeftParentColumnRow()!=null,"expansion flags");
        });
        test("display", () -> {
            check(read("gui-html",new CellGUIAttr()).isShowAsHTML(),"html");
            check(read("gui-image",new CellGUIAttr()).isShowAsImage(),"image mode");
            check(read("gui-default",new CellGUIAttr()).isShowAsDefault(),"default mode");
            check("=A2+1".equals(read("show-formula",new FormulaPresent()).getFormulaContent()),"formula");
            check(read("show-currency", new CurrencyLinePresent()).getCurrencyLineAttr().getintPart()==5,"currency");
            check("甲".equals(((CustomDictionary)read("show-dictionary",new DictPresent()).getDictionary()).getValue(0)),"dictionary");
        });
        test("text", () -> widget("text",new TextEditor()));
        test("textarea", () -> widget("textarea",new TextArea()));
        test("number", () -> widget("number",new NumberEditor()));
        test("date", () -> widget("date",new DateEditor()));
        test("combo", () -> widget("combo",new ComboBox()));
        test("combo_check", () -> widget("combo_check",new ComboCheckBox()));
        test("checkbox", () -> widget("checkbox",new CheckBox()));
        test("radio", () -> widget("radio",new RadioGroup()));
        test("checkbox_group", () -> widget("checkbox_group",new CheckBoxGroup()));
        test("tree", () -> widget("tree",new TreeEditor()));
        test("tree_combo", () -> widget("tree_combo",new TreeComboBoxEditor()));
        test("file", () -> widget("file",new MultiFileEditor()));
        test("button", () -> widget("button",new FreeButton()));
        test("formula dictionary", () -> {
            FormulaDictionary d=read("formula-dict",new FormulaDictionary());
            check("=A1".equals(d.getProduceFormula()),"formula");
        });
        System.exit(failures == 0 ? 0 : 1);
    }
}
