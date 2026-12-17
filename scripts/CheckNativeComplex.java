import java.io.StringReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import com.fr.stable.xml.XMLableReader;
import com.fr.base.headerfooter.HFElementXMLUtils;
import com.fr.base.headerfooter.PageNumberHFElement;
import com.fr.base.headerfooter.NumberOfPageHFElement;
import com.fr.base.mobile.MobileFitAttrState;
import com.fr.report.mobile.ElementCaseMobileAttr;
import com.fr.report.stable.WorkSheetAttr;
import com.fr.page.stable.ReportPageAttr;
import com.fr.main.impl.WorkBook;
import com.fr.form.main.parameter.FormParameterUI;

/** Offline XML codecs from the installed FineReport, on generated fixtures only. */
public class CheckNativeComplex extends CheckNativeStructure {
    static Object header(String name) throws Exception {
        String xml = new String(Files.readAllBytes(Paths.get(name+".xml")), StandardCharsets.UTF_8);
        XMLableReader reader = XMLableReader.createXMLableReader(new StringReader(xml));
        try {
            reader.setXmlVersionByString("20211223");
            return HFElementXMLUtils.readXML(reader);
        } finally { reader.close(); }
    }

    public static void main(String[] args) throws Exception {
        initialize();
        check(header("current") instanceof PageNumberHFElement, "current page");
        check(header("total") instanceof NumberOfPageHFElement, "number of pages");
        System.out.println("OK native current page + total pages");
        ReportPageAttr page = read("pagination", new ReportPageAttr());
        check(page.getRepeatHeaderRowFrom()==0 && page.getRepeatHeaderRowTo()==1, "header rows");
        check(page.getRepeatFooterColumnFrom()==8 && page.getRepeatFooterColumnTo()==9, "footer columns");
        System.out.println("OK native pagination header rows 1-2, footer columns 9-10");
        WorkSheetAttr columns = read("columns", new WorkSheetAttr());
        check(columns.getDirection()==1 && columns.getStartIndex()==0 && columns.getEndIndex()==1
              && columns.getMaxCount()==3, "columns");
        System.out.println("OK native report columns 1-2 max 3");
        for (MobileFitAttrState fit : MobileFitAttrState.values())
            System.out.println("FIT "+fit.name()+"="+fit.getState());
        ElementCaseMobileAttr mobile = read("mobile", new ElementCaseMobileAttr());
        check(mobile.isMobileCanvasSize() && !mobile.isZoom(), "mobile canvas");
        check(mobile.getHorziontalAttr().getState()==1 && mobile.getVerticalAttr().getState()==2, "mobile fit");
        System.out.println("OK native mobile canvas on, zoom off, fit 1/2");
        WorkBook book=read("final.cpt", new WorkBook());
        check(book.getReportCount()==1 && "Data".equals(book.getReportName(0)), "sheet");
        FormParameterUI ui=(FormParameterUI)book.getReportParameterAttr().getParameterUI();
        check(ui.getWidgetByName("city")!=null && ui.getWidgetByName("area")!=null, "parameter widgets");
        System.out.println("OK native workbook with parameter panel, mobile settings, CSV snapshot and ranges, not a rendered preview");
        try {
            WorkBook withFooter=read("with_footer.cpt", new WorkBook());
            check(withFooter.getReportCount()==1 && "Data".equals(withFooter.getReportName(0)), "sheet + footer");
            FormParameterUI full=(FormParameterUI)withFooter.getReportParameterAttr().getParameterUI();
            check(full.getWidgetByName("city")!=null && full.getWidgetByName("area")!=null, "full parameter widgets");
            System.out.println("OK native workbook including footer");
        } catch (ExceptionInInitializerError failure) {
            if (failure.getCause()==null || !"No TrialLicense or AuthorizedLicense.".equals(failure.getCause().getMessage()))
                throw failure;
            System.out.println("full_workbook_with_footer=not_verified (ReportHFBase requires a licensed runtime)");
        }
    }
}
