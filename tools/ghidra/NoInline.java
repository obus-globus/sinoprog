// Clear inline flags set by earlier experiments.
import ghidra.app.script.GhidraScript;
import ghidra.program.model.listing.*;
public class NoInline extends GhidraScript {
    @Override public void run() throws Exception {
        for (Function f : currentProgram.getFunctionManager().getFunctions(true)) if (f.isInline()) f.setInline(false);
    }
}
