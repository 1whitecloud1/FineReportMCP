import java.io.StringReader;
import com.fr.base.Parameter;
import com.fr.data.condition.*;
import com.fr.general.data.TableDataColumn;
import com.fr.data.SimpleDSColumn;
import com.fr.stable.ColumnRow;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.Arrays;

import com.fr.stable.xml.*;
import com.fr.data.impl.EmbeddedTableData;
import com.fr.report.cell.cellattr.core.group.*;
import com.fr.script.Calculator;
import com.fr.general.data.DataModel;

/** Local, isolated, synthetic embedded data only. No connection or preview. */
public class CheckNativeColumns {
    static void check(boolean ok, String label) {
        if (!ok) throw new AssertionError(label);
    }
    static <T extends XMLReadable> T read(String name, T obj) throws Exception {
        String data = new String(Files.readAllBytes(Paths.get(name + ".xml")), StandardCharsets.UTF_8);
        XMLableReader reader = XMLableReader.createXMLableReader(new StringReader(data));
        try {
            reader.setXmlVersionByString("20211223");
            reader.readXMLObject(obj);
            return obj;
        } finally { reader.close(); }
    }
    static DSColumn column(String name) throws Exception {
        DSColumn c = read(name, new DSColumn());
        check("sales".equals(c.getDSName()) && "amount".equals(c.getColumnName()), name+" binding");
        return c;
    }
    static Object operand(String name) throws Exception {
        CommonCondition c = (CommonCondition)column(name).getCondition();
        return c.getCompare().getValue();
    }
    static void rows(DataModel model, String name, int... expected) throws Exception {
        DSColumn col = column(name);
        Group[] result = col.dealwith_condition_group_sort_select_result(
            model, 1, new int[]{0,1,2,3}, Calculator.createCalculator());
        int[] actual = new int[result.length];
        int total = 0;
        for (int i=0;i<actual.length;i++) {
            double v = ((Number)result[i].getValue()).doubleValue();
            actual[i] = (int)v;
            check(v == actual[i], name+" fractional value "+v);
            total += actual[i];
        }
        check(Arrays.equals(expected,actual), name+" "+Arrays.toString(actual));
        System.out.println("OK "+name+" rows="+actual.length+" sum="+total);
    }
    static void run() throws Exception {
        // The standalone XML reader needs the normal Parameter tag mapping.
        com.fr.stable.script.CalculatorProviderContext.registerCalculatorProvider(Calculator.createCalculator());
        com.fr.stable.bridge.StableFactory.registerXMLDescription(
            com.fr.stable.ParameterProvider.XML_TAG, new Parameter());
        com.fr.stable.bridge.StableFactory.registerXMLDescription(
            com.fr.stable.FormulaProvider.XML_TAG, new com.fr.base.Formula());
        EmbeddedTableData data = read("table", new EmbeddedTableData());
        check(data.getRowCount()==4 && data.getColumnCount()==2, "fixture");
        DataModel dm = data.createDataModel(Calculator.createCalculator());
        rows(dm,"all",10,15,20,40);
        rows(dm,"east",10,20);
        rows(dm,"empty");
        rows(dm,"and",20);
        rows(dm,"or",10,15,20);
        rows(dm,"top",10,15);
        rows(dm,"bottom",20,40);
        rows(dm,"odd",10,20);
        rows(dm,"even",15,40);
        rows(dm,"serial",10,20);
        check("LEN(region)>0".equals(((FormulaCondition)column("formula").getCondition()).getFormula()),"formula");
        ColumnRow parent = (ColumnRow)operand("parent");
        check(parent.getColumn()==0 && parent.getRow()==0,"parent");
        SimpleDSColumn ext = (SimpleDSColumn)operand("related");
        check("sales".equals(ext.getDsName()) && "region".equals(TableDataColumn.getColumnName(ext.getColumn())),"related");
        check("area".equals(((Parameter)operand("parameter")).getName()),"parameter");
        check("=10+2".equals(read("formula-operand", new com.fr.base.Formula()).getContent()), "formula payload");
        System.out.println("OK formula, parent, related, parameter, formula payload");
        System.out.println("full XMLable formula operand = not_verified: plugin context unavailable");
        CustomGrouper custom = (CustomGrouper)column("custom").getGrouper();
        check(custom.getConditionGroups().length==1 && custom.getOther()==0 &&
              "east".equals(custom.getConditionGroups()[0].getDisplay()) &&
              custom.isMore() && custom.isForce() && "other".equals(custom.getOtherdisplay()),
              "custom group flags "+custom.isMore()+" "+custom.isForce()+" "+custom.getOtherdisplay());
        FunctionGrouper fg = (FunctionGrouper)column("computed").getGrouper();
        check("ROUND($$$,0)".equals(fg.getFormulaContent()), "computed grouping");
        System.out.println("OK custom and formula groups");
        rows(dm,"sum",30);
        rows(dm,"count",2);
        rows(dm,"average",15);
        rows(dm,"min",10);
        rows(dm,"max",20);
        try {
            DSColumn asc = column("ascending"), desc = column("descending");
            check(asc.getOrder()==1 && desc.getOrder()==2 && "amount".equals(desc.getSortFormula()),
                  "legacy order and expression XML");
            System.out.println("OK legacy sorting attributes (XML only)");
            Group[] observed = desc.dealwith_condition_group_sort_select_result(
                dm, 1, new int[]{2,1,0,3}, Calculator.createCalculator());
            Object[] values = new Object[observed.length];
            for (int i=0;i<observed.length;i++) values[i] = observed[i].getValue();
            System.out.println("legacy sort standalone observed="+Arrays.toString(values));
            check(column("multi").getCellSortAttr().getSortExpressions().size()==2, "two sort rules");
            rows(dm,"descending",40,20,15,10);
            System.out.println("OK native sort");
        } catch (ExceptionInInitializerError e) {
            if (e.getCause() == null || !String.valueOf(e.getCause()).contains("No TrialLicense or AuthorizedLicense"))
                throw e;
            System.out.println("native sort = not_verified: authorization required");
        }
    }
    public static void main(String[] args) throws Exception {
        try { run(); }
        catch (Throwable t) { t.printStackTrace(); System.exit(1); }
        System.exit(0);
    }
}
