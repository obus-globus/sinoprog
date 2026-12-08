"""cJTAG (IEEE 1149.7, OScan1-style) wire layer, ported from the SC LINK V3.40 firmware.

Every function names the firmware routine it mirrors (addresses in re/sclink_v340.bin, base 0x08005000).
Bits go LSB first. A shift "cell" is 3 clock pulses: host drives TDI, host drives TMS, target drives TDO.
Outside the shift states the TAP is walked with plain clock pulses where DIO carries TMS.
"""
from __future__ import annotations

from .wire import Backend, sleep_us


class CJtag:
    def __init__(self, io: Backend, half_period_us: float = 0.0, slow_flag: bool = True):
        self.io = io
        self.hp = half_period_us
        # Firmware flag 0x20000011 (= ICInformation[4] & 3); 1 for SC95F757x/857x. Adds a few waits.
        self.slow = slow_flag
        # TDO shift register exactly like the firmware's word at 0x20000014: new bit enters at bit 31.
        self.sr = 0
        self.sr_snap = 0  # firmware 0x20000018: SR value taken before the last cell's TDO

    # --- primitives (FUN_0801779c .. FUN_0801785c) -------------------------------------------
    def _ch(self):
        self.io.clk(1)
        if self.hp:
            sleep_us(self.hp)

    def _cl(self):
        self.io.clk(0)
        if self.hp:
            sleep_us(self.hp)

    def pulse(self):
        self._ch()
        self._cl()

    def _shift_in(self, bit: int):
        self.sr = (self.sr >> 1) | (0x80000000 if bit else 0)

    def tms(self, *bits: int):
        """TAP walk outside shift states: DIO = TMS, one clock each (e.g. FUN_08013138 = 1,0,0)."""
        for b in bits:
            self.io.dio(b)
            self.pulse()

    def cell(self, tdi: int, tms: int, sample: bool = True, fast: bool = False) -> int:
        """One OScan1 shift cell. fast=True is the byte-layer variant (FUN_08014014, 08014364,
        080148ec), which drives DIO low before releasing it; the scan routines (FUN_08012fe0,
        0801316a, 0801483c) release it straight from the TMS level."""
        io = self.io
        io.dio(tdi)
        self.pulse()
        io.dio(tms)
        self._ch()
        if fast:
            io.dio(0)
        io.dio_release()
        self._cl()
        self.sr_snap = self.sr
        self._ch()
        bit = io.dio_read() if sample else 0
        self._cl()
        io.dio_drive_low()
        if sample:
            self._shift_in(bit)
        return bit

    def idle_low(self):
        """CLK low, DIO low (end of most firmware routines)."""
        self.io.clk(0)
        self.io.dio(0)

    # --- activation (FUN_08008524, FUN_08011d5e, FUN_08011d9a, FUN_08011d14) ------------------
    def escape(self, edges: int):
        """FUN_08011d5e: CLK held high, DIO toggled `edges` times (8 = reset, 6 = selection)."""
        self.io.clk(1)
        for i in range(edges):
            self.io.dio(1 if i % 2 == 0 else 0)
        self.io.dio(0)
        self.io.clk(0)

    def bits4(self, v: int):
        """FUN_08011d9a: 4 TMSC bits, LSB first (OAC / EC)."""
        for i in range(4):
            self.io.dio((v >> i) & 1)
            self.pulse()
        self.io.dio(0)

    def check_packet(self, n: int = 12):
        """FUN_08011d14."""
        self.pulse()
        for i in range(n):
            self.io.dio(1 if i % 2 == 0 else 0)
            self.pulse()
        self.pulse()
        self.pulse()
        self.io.dio(0)
        self._cl()

    def reset_escape(self):
        """FUN_08008524: lines out low, reset escape, ~45 us, one clock."""
        self.io.lines_drive_low()
        self.escape(8)
        sleep_us(50)
        self.pulse()

    def activate(self, oac: int = 0xC):
        """Body of the FUN_0800824c loop up to the ID read."""
        self.io.lines_drive_low()
        self.escape(6)
        self.bits4(oac)
        self.bits4(0xC)
        self.check_packet(12)
        self.idle_low()
        sleep_us(5)

    def tap_reset(self):
        """FUN_08013364: 11x TMS=1 (Test-Logic-Reset), 3x TMS=0 (Run-Test/Idle)."""
        self.idle_low()
        self.tms(*([1] * 11), 0, 0, 0)
        self.idle_low()

    # --- IR / DR scans (FUN_0801316a, FUN_08012fe0 + FUN_08013138/FUN_08013100) ---------------
    def ir(self, value: int, nbits: int = 4, post: int = 3, pre: int = 0):
        self.idle_low()
        self.tms(1, 1, 0, 0)  # RTI -> Shift-IR
        for _ in range(pre):
            self.cell(1, 0, sample=False)
        for i in range(nbits):
            last = i == nbits - 1 and post == 0
            self.cell((value >> i) & 1, int(last), sample=False)
        for i in range(post):
            self.cell(1, int(i == post - 1), sample=False)
        self.tms(1, 0)  # Exit1 -> Update -> RTI
        self.idle_low()

    def dr_enter(self):
        """FUN_08013138: RTI -> Shift-DR."""
        self.idle_low()
        self.tms(1, 0, 0)

    def dr_exit(self):
        """FUN_08013100: Exit1 -> Update -> RTI (60 us in Update when the slow flag is set)."""
        self.io.dio(1)
        self.pulse()
        if self.slow:
            sleep_us(60)
        self.io.dio(0)
        self.pulse()
        self.idle_low()

    def dr(self, value: int, nbits: int, post: int = 1, pre: int = 0) -> int:
        """FUN_08012fe0. Returns the shift register (TDO bits, newest at bit 31)."""
        self.dr_enter()
        for _ in range(pre):
            self.cell(0, 0)
        for i in range(nbits):
            last = i == nbits - 1 and post == 0
            self.cell((value >> i) & 1, int(last))
        for i in range(post):
            self.cell(0, int(i == post - 1))
        self.dr_exit()
        return self.sr

    # --- byte layer inside Shift-DR (FUN_08014014 and wrappers) --------------------------------
    def byte(self, b: int, post: int = 0, exit_on_last: bool = False) -> None:
        """FUN_08014014(post, b, flags): 8 data cells (+ `post` extra TDI=0 cells), TMS=1 on the
        very last cell when exit_on_last. Wrappers: 0801434c/08014358 = byte(b),
        08014340 = byte(b, 1, True), 080142f0 = byte(b, 1)."""
        for i in range(8):
            last = exit_on_last and post == 0 and i == 7
            self.cell((b >> i) & 1, int(last), fast=True)
        for i in range(post):
            self.cell(0, int(exit_on_last and i == post - 1), fast=True)

    def write9(self, b: int, first: bool):
        """FUN_08014364 (via FUN_080142fc): 9 write-only cells, TMS=0; 65 us pause after
        bit 1 of the first byte when the slow flag is set."""
        for i in range(9):
            self.cell((b >> i) & 1, 0, sample=False, fast=True)
            if i == 1 and first and self.slow:
                sleep_us(65)

    def pause_resume(self):
        """FUN_08014718 / 080146f8+08014818+080146f8: Exit1 -> Pause -> Exit2 -> Shift."""
        self.tms(0, 1, 0)
        self.io.dio(0)
