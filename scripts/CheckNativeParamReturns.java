import com.fr.form.main.parameter.FormParameterUI;
import com.fr.form.ui.ComboCheckBox;
import com.fr.form.ui.ReturnTypeProvider;
import com.fr.form.ui.Widget;
import com.fr.main.impl.WorkBook;

/** Read complete local copies using the vendor XML reader, not our own parser. */
public class CheckNativeParamReturns {
    private static Widget widget(String path, String key) throws Exception {
        WorkBook book = CheckNativeStructure.read(path, new WorkBook());
        FormParameterUI ui = (FormParameterUI) book.getReportParameterAttr().getParameterUI();
        Widget widget = ui.getWidgetByName(key);
        CheckNativeStructure.check(widget instanceof ComboCheckBox, "wrong class: " + key);
        return widget;
    }

    private static void format(Widget widget, String delimiter, String start, String end, String value) {
        ReturnTypeProvider fmt = (ReturnTypeProvider) widget;
        CheckNativeStructure.check(fmt.isReturnString(), "string required");
        CheckNativeStructure.check(delimiter.equals(fmt.getDelimiter()), "delimiter");
        CheckNativeStructure.check(start.equals(fmt.getStartSymbol()) && end.equals(fmt.getEndSymbol()), "wrappers");
        Object raw = ((ComboCheckBox)widget).getWidgetValue();
        CheckNativeStructure.check(raw instanceof com.fr.form.ui.WidgetValue, "widget value");
        CheckNativeStructure.check(value.equals(((com.fr.form.ui.WidgetValue)raw).getValue()), "default");
    }

    public static void main(String[] args) throws Exception {
        CheckNativeStructure.initialize();
        com.fr.stable.bridge.StableFactory.registerXMLDescription(
              com.fr.page.PaperSettingProvider.XML_TAG, new com.fr.page.stable.PaperSetting());
        com.fr.stable.bridge.StableFactory.registerMarkedClass(
              com.fr.page.PaperSettingProvider.XML_TAG, com.fr.page.stable.PaperSetting.class);
        if (java.nio.file.Files.exists(java.nio.file.Paths.get("scores.cpt")) &&
                !java.nio.file.Files.exists(java.nio.file.Paths.get("panel-only.flag"))) {
            WorkBook original = CheckNativeStructure.read("scores.cpt", new WorkBook());
            FormParameterUI panel = (FormParameterUI) original.getReportParameterAttr().getParameterUI();
            CheckNativeStructure.check(panel.getWidgetByName("p_ids") instanceof com.fr.form.ui.CheckBoxGroup,
                    "source class");
            System.out.println("OK installed original, prior to conversion");
        }
        Widget ids = widget("converted.cpt", "p_ids");
        format(ids, ",", "", "", "001,002");
        System.out.println("OK CheckBoxGroup -> native ComboCheckBox, string CSV and IDs with leading zeros");
        Widget custom = widget("edited.cpt", "custom");
        format(custom, "||", "(", ")", "(A,B||C)");
        CheckNativeStructure.check(!((ReturnTypeProvider)widget("edited.cpt", "arr")).isReturnString(), "array");
        System.out.println("OK delimiter, start/end, embedded comma and unchanged array");
        for (String key : new String[]{"area", "province", "city"}) {
            Widget w = widget("cascade.cpt", key);
            format(w, "','", "", "", "AA','BB");
            CheckNativeStructure.check(((ComboCheckBox)w).getDictionary() instanceof com.fr.data.impl.TableDataDictionary, key);
        }
        System.out.println("OK three native ComboCheckBox levels, dictionaries and string defaults");
    }
}
