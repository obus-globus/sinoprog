// Pre-analysis: add SRAM/peripheral blocks and mark vector-table entries as functions.
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.mem.*;

public class Setup extends GhidraScript {
    @Override
    public void run() throws Exception {
        Memory mem = currentProgram.getMemory();
        // Flash read-only so the decompiler folds literal-pool constants (peripheral addresses)
        for (MemoryBlock b : mem.getBlocks()) if (b.isInitialized()) b.setWrite(false);
        Address ram = toAddr(0x20000000L);
        if (mem.getBlock(ram) == null) {
            mem.createUninitializedBlock("SRAM", ram, 0x10000, false).setWrite(true);
        }
        Address per = toAddr(0x40000000L);
        if (mem.getBlock(per) == null) {
            MemoryBlock b = mem.createUninitializedBlock("PERIPH", per, 0x30000, false);
            b.setVolatile(true); b.setWrite(true);
        }
        Address scs = toAddr(0xE000E000L);
        if (mem.getBlock(scs) == null) {
            MemoryBlock b = mem.createUninitializedBlock("SCS", scs, 0x1000, false);
            b.setVolatile(true); b.setWrite(true);
        }
        Address base = mem.getBlocks()[0].getStart();
        for (int i = 1; i < 64; i++) {
            long v = mem.getInt(base.add(i * 4L)) & 0xffffffffL;
            if ((v & 1) == 1 && v >= 0x08000000L && v < 0x08100000L) {
                Address f = toAddr(v & ~1L);
                disassemble(f);
                createFunction(f, i == 1 ? "Reset_Handler" : String.format("vec_%02d", i));
            }
        }
    }
}
