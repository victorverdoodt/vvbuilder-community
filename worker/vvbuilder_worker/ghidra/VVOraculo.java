// O lado Ghidra do oráculo de projeto (oraculo_servico.py): roda no analyzeHeadless com o projeto já analisado, só
// leitura, e grava a resposta em texto no arquivo pedido.
//
//   args: <modo> <alvo> <saida> [n] [varios]
//   varios: o analyzeHeadless roda o script em vários programas (os overlays de um slot): a resposta de cada um vai
//   acrescentada, com o nome do programa, e o programa que não tem o alvo não escreve nada.
//   modo: decompilar | desmontar | xrefs | simbolos
//   alvo: endereço (0x80012345) ou nome de símbolo; em simbolos, o filtro (com * e ?)
//@category VVBuilder

import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.Instruction;
import ghidra.program.model.symbol.Reference;
import ghidra.program.model.symbol.Symbol;
import ghidra.program.model.symbol.SymbolIterator;

import java.io.FileOutputStream;
import java.io.OutputStreamWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;

public class VVOraculo extends GhidraScript {

    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        if (a.length < 3) {
            throw new IllegalArgumentException("uso: VVOraculo.java <modo> <alvo> <saida> [n]");
        }
        String modo = a[0], alvo = a[1], saida = a[2];
        int n = a.length > 3 ? Integer.parseInt(a[3]) : 40;
        boolean varios = a.length > 4 && a[4].equals("varios");
        StringBuilder out = new StringBuilder();
        if (modo.equals("simbolos")) {
            SymbolIterator it = currentProgram.getSymbolTable().getSymbolIterator(alvo, false);
            int i = 0;
            while (it.hasNext() && i < n) {
                Symbol s = it.next();
                out.append(s.getAddress()).append("  ").append(s.getSymbolType()).append("  ").append(s.getName(true)).append('\n');
                i++;
            }
        } else {
            Address addr = resolver(alvo);
            if (addr == null) {
                out.append("ERRO: endereço ou símbolo não encontrado: ").append(alvo).append('\n');
            } else if (modo.equals("decompilar")) {
                Function f = getFunctionContaining(addr);
                if (f == null) {
                    out.append("ERRO: nenhuma função contém ").append(addr).append('\n');
                } else {
                    DecompInterface ifc = new DecompInterface();
                    ifc.openProgram(currentProgram);
                    DecompileResults r = ifc.decompileFunction(f, 120, monitor);
                    if (r == null || !r.decompileCompleted() || r.getDecompiledFunction() == null) {
                        out.append("ERRO: o decompilador falhou em ").append(f.getName()).append(": ")
                           .append(r == null ? "?" : r.getErrorMessage()).append('\n');
                    } else {
                        out.append("// ").append(f.getName()).append(" @ ").append(f.getEntryPoint()).append('\n');
                        out.append(r.getDecompiledFunction().getC());
                    }
                    ifc.dispose();
                }
            } else if (modo.equals("desmontar")) {
                Instruction ins = getInstructionAt(addr);
                if (ins == null) {
                    ins = getInstructionAfter(addr);
                }
                for (int i = 0; ins != null && i < n; i++) {
                    Function f = getFunctionContaining(ins.getAddress());
                    out.append(ins.getAddress()).append("  ").append(ins).append(f != null && f.getEntryPoint().equals(ins.getAddress()) ? "    ; " + f.getName() : "").append('\n');
                    ins = ins.getNext();
                }
            } else if (modo.equals("xrefs")) {
                int i = 0;
                for (Reference r : getReferencesTo(addr)) {
                    if (i++ >= n) {
                        break;
                    }
                    Function f = getFunctionContaining(r.getFromAddress());
                    out.append(r.getFromAddress()).append("  ").append(r.getReferenceType()).append("  ")
                       .append(f == null ? "-" : f.getName()).append('\n');
                }
            } else {
                out.append("ERRO: modo desconhecido: ").append(modo).append('\n');
            }
        }
        String texto = out.toString();
        if (varios) {
            if (texto.isEmpty() || texto.startsWith("ERRO")) {
                return;
            }
            texto = "== " + currentProgram.getName() + " @ " + currentProgram.getMinAddress() + "\n" + texto;
        }
        try (Writer w = new OutputStreamWriter(new FileOutputStream(saida, varios), StandardCharsets.UTF_8)) {
            w.write(texto);
        }
    }

    private Address resolver(String alvo) {
        try {
            Address x = toAddr(alvo);
            if (x != null && currentProgram.getMemory().contains(x)) {
                return x;
            }
        } catch (Exception e) {
            // não é endereço: tenta como símbolo
        }
        for (Symbol s : currentProgram.getSymbolTable().getSymbols(alvo)) {
            return s.getAddress();
        }
        Function f = getFunction(alvo);
        return f == null ? null : f.getEntryPoint();
    }
}
