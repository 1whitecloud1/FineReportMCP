import java.nio.file.Files;
import java.nio.file.Paths;
import java.nio.charset.StandardCharsets;
import com.fr.main.impl.WorkBook;

/** Invoked only for explicitly approved digests. Never execute formulas, SQL or reports. */
public class CheckNativeValidation extends CheckNativeStructure {
    public static void main(String[] args) throws Exception {
        if (".fvs".equals(args[0])) {
            String data=new String(Files.readAllBytes(Paths.get("store.json")),StandardCharsets.UTF_8);
            com.fr.json.JSONObject store=new com.fr.json.JSONObject(data);
            check(store.getJSONArray("stories").length()>0,"story count");
            return;
        }
        check(".cpt".equals(args[0]),"unsupported template");
        initialize();
        WorkBook book;
        try {
            book=read("input.cpt",new WorkBook());
        } catch (ExceptionInInitializerError failure) {
            if (failure.getCause()==null || !"No TrialLicense or AuthorizedLicense.".equals(failure.getCause().getMessage()))
                throw failure;
            System.exit(73);  // Offline licensing failure: explicitly NOT verified.
            return;
        }
        check(book.getReportCount()>0,"sheet count");
        for(int n=0;n<book.getReportCount();n++) {
            check(book.getReport(n)!=null,"unreadable report");
        }
    }
}
