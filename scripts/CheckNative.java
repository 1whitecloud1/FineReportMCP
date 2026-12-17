import java.nio.file.*;
import java.nio.charset.StandardCharsets;
import com.fr.data.impl.*;
import com.fr.data.impl.storeproc.StoreProcedure;
import com.fr.stable.xml.*;

/** Read only synthetic fixtures with the installed FineReport XML readers. */
public class CheckNative {
    static void check(boolean ok, String message) {
        if (!ok) throw new AssertionError(message);
    }
    static void read(String name, XMLable obj) throws Exception {
        String text = new String(Files.readAllBytes(Paths.get(name + ".xml")), StandardCharsets.UTF_8);
        XMLableReader in = XMLableReader.createXMLableReader(new java.io.StringReader(text));
        try {
            in.setXmlVersionByString("20211223");
            in.readXMLObject(obj);
        } finally { in.close(); }
    }
    static void run() throws Exception {
        EmbeddedTableData e = new EmbeddedTableData();
        read("embedded", e);
        check(e.getRowCount() == 60 && e.getColumnCount() == 4, "embedded dimensions " + e.getRowCount() + "/" + e.getColumnCount());
        check(e.getColumnName(0).equals("城市"), "Chinese field name");
        for(int i = 0; i < 60; i++) {
            check(("中文\t数据\n" + i).equals(e.getValueAt(i,0)), "string row " + i);
            check(Integer.valueOf(i).equals(e.getValueAt(i,1)), "integer row " + i);
            check(Boolean.valueOf(i%2==0).equals(e.getValueAt(i,2)), "boolean row " + i);
            check(Double.valueOf(i+0.25).equals(e.getValueAt(i,3)), "double row " + i);
        }
        EmbeddedTableData types = new EmbeddedTableData();
        read("types", types);
        check(types.getRowCount() == 1 && types.getColumnCount() == 7, "type fixture");
        Object[] expected = {
            new java.math.BigDecimal("123456789123"), Double.valueOf(1.5),
            new java.math.BigDecimal("123.456789123"), new java.math.BigDecimal("123456789123456789123"),
            java.sql.Date.valueOf("2026-12-15"),
            new java.text.SimpleDateFormat("yyyy-MM-dd HH:mm:ss").parse("2026-12-15 08:01:02"),
            java.sql.Timestamp.valueOf("2026-12-15 08:01:02")
        };
        for (int i = 0; i < expected.length; i++) {
            Object v = types.getValueAt(0, i);
            check(expected[i].equals(v) && expected[i].getClass() == v.getClass(), "native type/value " + i);
        }
        UnionTableData union = new UnionTableData();
        read("union", union);
        check(union.getTableDataCount() == 2 && union.getTableDataName(1).equals("other"), "union");
        RecursionTableData t = new RecursionTableData();
        read("tree",t);
        check(t.getOriginalTableDataName().equals("embedded") && t.getMarkFieldIndex()==1 &&
              t.getMarkFieldName().equals("编码") && t.getParentmarkFieldIndex()==0,"tree");
        ConditionTableData r = new ConditionTableData();
        read("relation", r);
        check(r.getTableDataCount()==2 && r.getTableDataName(0).equals("embedded") &&
              r.getConditionContent(0).equals("=1=1"), "relation");
        ExcelTableData f = new ExcelTableData();
        read("excel",f);
        check(f.needColumnName() && f.getFilePath().equals("reportlets/data.xlsx"),"excel");
        StoreProcedure sp = new StoreProcedure();
        read("procedure", sp);
        check(sp.getQuery().equals("{call demo(?)}") && sp.getParameters().length==1 &&
              sp.getParameters()[0].getType()==12 && sp.getParameters()[0].getSchema()==2147483646, "procedure");
        ClassTableData c = new ClassTableData();
        read("program", c);
        check(c.getClassName().equals("example.Demo"), "program");
        DBTableData q = new DBTableData();
        read("sql", q);
        check(q.getQuery().contains("FROM sales"), "sql");
        System.out.println("Native XML read OK: embedded (11 types), tree, relation, union, Excel, procedure, program, SQL");
    }
    public static void main(String[] args) {
        try { run(); System.exit(0); }
        catch (Throwable ex) { ex.printStackTrace(); System.exit(1); }
    }
}
