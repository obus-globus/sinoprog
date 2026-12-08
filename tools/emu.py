"""Run SC LINK V3.40 firmware routines in Unicorn and compare their tCK/tDIO activity with sinoprog.

Usage: uv run python tools/emu.py   (prints PASS/FAIL per routine)
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MODE_THUMB, Uc
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from sinoprog.cjtag import CJtag  # noqa: E402
from sinoprog.target import SC95F  # noqa: E402
from sinoprog.wire import TraceBackend  # noqa: E402

IMG = (ROOT / "re/sclink_v340.bin").read_bytes()
BASE = 0x08005000
GPIOA = 0x40010800
BB = 0x42000000 + (GPIOA - 0x40000000) * 32
RET = 0x08004000
DELAYS = [0x0800752A, 0x08007506, 0x080074E8, 0x080074D0, 0x08007484, 0x080074B6, 0x0800749C, 0x08007478, 0x08007462, 0x08007468]
CLK, DIO = 1 << 9, 1 << 10


class PinModel:
    """Change-only event stream: C0/C1 clock, Do0/Do1 DIO driven at level, Dz released, R read."""

    def __init__(self):
        self.clk = None
        self.dio_out = None
        self.odr_dio = 0
        self.ev: list[str] = []

    def set_clk(self, v):
        if v != self.clk:
            self.clk = v
            self.ev.append(f"C{v}")

    def set_odr_dio(self, v):
        if v != self.odr_dio:
            self.odr_dio = v
            if self.dio_out:
                self.ev.append(f"Do{v}")

    def set_mode(self, out):
        if out != self.dio_out:
            self.dio_out = out
            self.ev.append(f"Do{self.odr_dio}" if out else "Dz")

    def read(self):
        self.ev.append("R")


def py_events(trace: TraceBackend) -> list[str]:
    m = PinModel()
    for e in trace.events:
        if e in ("C0", "C1"):
            m.set_clk(int(e[1]))
        elif e in ("D0", "D1"):
            if not m.dio_out:  # GpiodBackend.dio() switches to output at the new level
                m.odr_dio = int(e[1])
                m.set_mode(True)
            else:
                m.set_odr_dio(int(e[1]))
        elif e == "Dz":
            m.set_mode(False)
        elif e == "D0o":
            m.odr_dio = 0
            m.set_mode(True)
        elif e == "LOW":
            m.set_clk(0)
            m.odr_dio = 0
            m.set_mode(True)
        elif e.startswith("R"):
            m.read()
    return m.ev


class Emu:
    def __init__(self, tdo: list[int], flags: dict[int, int], buf: bytes = b""):
        uc = self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        uc.mem_map(0x08000000, 0x40000)
        uc.mem_write(BASE, IMG)
        uc.mem_write(RET, b"\x00\xbf" * 4)
        uc.mem_map(0x20000000, 0x10000)
        uc.mem_map(0x40000000, 0x30000)
        uc.mem_map(0x42200000, 0x40000)
        uc.mem_map(0xE000E000, 0x1000)
        for off, v in flags.items():
            uc.mem_write(0x2000000C + off, bytes([v]))
        uc.mem_write(0x20001B9C, buf)
        self.tdo = list(tdo)
        self.pins = PinModel()
        self.odr = 0
        self.crh = 0x44444444
        uc.hook_add(UC_HOOK_MEM_WRITE, self.on_write, begin=GPIOA, end=GPIOA + 0x18)
        uc.hook_add(UC_HOOK_MEM_WRITE, self.on_bb_write, begin=BB, end=BB + 0x18 * 32)
        uc.hook_add(UC_HOOK_MEM_READ, self.on_read, begin=GPIOA + 8, end=GPIOA + 0xB)
        for a in DELAYS:
            uc.hook_add(UC_HOOK_CODE, self.on_delay, begin=a, end=a)

    def _apply_odr(self, new):
        self.odr = new & 0xFFFF
        self.pins.set_clk(1 if self.odr & CLK else 0)
        self.pins.set_odr_dio(1 if self.odr & DIO else 0)
        self.uc.mem_write(GPIOA + 0xC, struct.pack("<I", self.odr))

    def _apply_crh(self, v):
        self.crh = v
        mode = (v >> 8) & 0xF
        if mode in (0x1, 0x2, 0x3, 0x5, 0x6, 0x7):
            self.pins.set_mode(True)
        elif mode in (0x4, 0x8):
            self.pins.set_mode(False)
        mclk = (v >> 4) & 0xF
        if mclk not in (0x1, 0x2, 0x3, 0x5, 0x6, 0x7):
            pass  # CLK released; firmware never does this mid-protocol

    def on_write(self, uc, access, addr, size, value, _):
        off = addr - GPIOA
        if off == 0x4:
            self._apply_crh(value)
        elif off == 0xC:
            self._apply_odr(value)
        elif off == 0x10:
            self._apply_odr((self.odr | (value & 0xFFFF)) & ~(value >> 16))
        elif off == 0x14:
            self._apply_odr(self.odr & ~value)

    def on_bb_write(self, uc, access, addr, size, value, _):
        rel = addr - BB
        reg, bit = rel // 32, (rel % 32) // 4
        if reg == 0xC:
            self._apply_odr(self.odr | (1 << bit) if value & 1 else self.odr & ~(1 << bit))
        elif reg == 0xD:
            bit += 8
            self._apply_odr(self.odr | (1 << bit) if value & 1 else self.odr & ~(1 << bit))

    def on_read(self, uc, access, addr, size, value, _):
        v = self.tdo.pop(0) if self.tdo else 0
        self.pins.read()
        uc.mem_write(GPIOA + 8, struct.pack("<I", DIO if v else 0))

    def on_delay(self, uc, address, size, _):
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def call(self, fn, *args):
        uc = self.uc
        regs = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]
        stack = list(args[4:])
        sp = 0x2000F000 - 4 * len(stack)
        for i, a in enumerate(stack):
            uc.mem_write(sp + 4 * i, struct.pack("<I", a & 0xFFFFFFFF))
        for r, a in zip(regs, args):
            uc.reg_write(r, a)
        uc.reg_write(UC_ARM_REG_SP, sp)
        uc.reg_write(UC_ARM_REG_LR, RET | 1)
        uc.emu_start(fn | 1, RET, count=20_000_000)
        return uc.reg_read(UC_ARM_REG_R0)


def bits(v, n=8):
    return [(v >> i) & 1 for i in range(n)]


FLAGS = {0: 0, 1: 0, 2: 0, 3: 1, 5: 1, 6: 0x44, 7: 0}


def compare(name, fw_fn, fw_args, py_call, tdo, buf=b""):
    emu = Emu(tdo, FLAGS, buf)
    # start both from a common idle state: CLK low, DIO driven low
    emu._apply_crh((emu.crh & ~0xFF0) | 0x330)
    emu._apply_odr(0)
    emu.pins.ev.clear()
    emu.call(fw_fn, *fw_args)
    fw = emu.pins.ev
    tr = TraceBackend(tdo=list(tdo))
    tgt = SC95F(CJtag(tr, slow_flag=True))
    pm_prefix = ["LOW"]
    tr.events.extend(pm_prefix)
    n0 = len(py_events(tr))
    try:
        py_call(tgt)
    except Exception as e:  # noqa: BLE001
        print(f"  (python raised {type(e).__name__}: {e})")
    py = py_events(tr)[n0:]
    ok = fw == py
    print(f"{'PASS' if ok else 'FAIL'} {name}: fw {len(fw)} events, py {len(py)} events")
    if not ok:
        i = next((k for k in range(min(len(fw), len(py))) if fw[k] != py[k]), min(len(fw), len(py)))
        print("   first diff at", i)
        print("   fw:", " ".join(fw[max(0, i - 12): i + 12]))
        print("   py:", " ".join(py[max(0, i - 12): i + 12]))
    return ok


def main():
    results = []
    results.append(compare("tap_reset FUN_08013364", 0x08013364, (), lambda t: t.jt.tap_reset(), []))
    results.append(compare("read_tap_id FUN_080123d4", 0x080123D4, (), lambda t: t.read_tap_id(0xE),
                           bits(0, 0) + bits(0xC955, 17)))
    results.append(compare("init FUN_08013294", 0x08013294, (),
                           lambda t: (t.jt.ir(10), t.jt.dr(0x80, 8, post=1), t.jt.ir(3)), []))
    results.append(compare("activate+id FUN_0800824c(2,1,..)", 0x0800824C, (2, 1, 0xC900, 0xDE00),
                           lambda t: (t.jt.activate(0xC), t.read_tap_id(0xE)), bits(0xC955 << 0, 17)))
    results.append(compare("reset escape FUN_08008524", 0x08008524, (), lambda t: t.jt.reset_escape(), []))
    results.append(compare("signature FUN_08012390", 0x08012390, (), lambda t: t.read_signature(),
                           [0] * 8 + bits(0x4D) + bits(0x54) + bits(0x50) + [0]))
    results.append(compare("cmd B1 FUN_080133a6", 0x080133A6, (), lambda t: t.cmd_b(0xB1, 0x55), []))
    results.append(compare("write enable FUN_08013c64", 0x08013C64, (), lambda t: t.write_enable(True), []))
    sp, addr = 0xF1, 0x218
    tdo = [0] * 8 + bits(0xD3) + bits(sp) + bits(addr >> 8)
    for w in (0x11223344, 0x55667788):
        tdo += bits(w, 32) + [1, 0, 0]
    results.append(compare("read FUN_08013d60(0xff,F1,0x218,8)", 0x08013D60, (0xFF, sp, addr, 8),
                           lambda t: t.read(sp, addr, 8), tdo))
    data = bytes(range(0x10, 0x18))
    tdo = [0] * 8 + bits(0xC1) + bits(0) + bits(0x01) + [0] * 200
    results.append(compare("program FUN_0801353c(0xff,0,0x100,8)", 0x0801353C, (0xFF, 0, 0x100, 8),
                           lambda t: t.program(0, 0x100, data), tdo, buf=data))
    tdo = [0] * 25 + [0] * 8 + bits(0xC6) + bits(0) + bits(0x02) + bits(0x00) + [0] * 50
    results.append(compare("sector erase FUN_080133e8(0,0,0x200)", 0x080133E8, (0, 0, 0x200),
                           lambda t: t.erase(0, 0x200), tdo))
    tdo = [0] * 25 + [0] * 8 + bits(0xC9) + bits(0) + bits(0) + bits(0) + [0] * 50
    results.append(compare("mass erase FUN_080133e8(0xff,0,0)", 0x080133E8, (0xFF, 0, 0),
                           lambda t: t.erase(None), tdo))
    results.append(compare("full entry FUN_080082dc(2)", 0x080082DC, (2,), lambda t: t.enter(),
                           bits(0xC955, 17) + bits(0xC955, 17)))
    results.append(compare("full entry, DE variant FUN_080082dc(2)", 0x080082DC, (2,), lambda t: t.enter(),
                           bits(0xDE8C, 17) + bits(0xDE8C, 17)))
    results.append(compare("entry with noise first FUN_080082dc(2)", 0x080082DC, (2,), lambda t: t.enter(),
                           bits(0xFFFF, 17) + bits(0x0002, 17) + bits(0xDE8C, 17) + bits(0xDE8C, 17)))
    print(f"{sum(results)}/{len(results)} match")


if __name__ == "__main__":
    main()
