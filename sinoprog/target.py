"""SC95F (core 0xCD, family 'D') target operations, ported from SC LINK V3.40.

Command bytes go through Shift-DR (IR = 3 after connect). The target echoes each byte one byte late,
which the firmware uses as an acknowledge.
"""
from __future__ import annotations

import time

from .cjtag import CJtag
from .wire import sleep_us

SPACE_CODE = 0x00   # APROM (main flash); firmware uses addr >> 16 as the space byte
SPACE_EE = 0x02     # second array (EEPROM / LDROM area); exact meaning not yet confirmed
SPACE_INFO = 0xF1   # IFB: chip ID, customer option bytes


class TargetError(Exception):
    pass


def _bytes_of(sr: int, first_cell: int, ncells: int) -> int:
    """Pick 8 TDO bits out of the firmware-style shift register after `ncells` cells were shifted."""
    shift = 32 - ncells + first_cell
    return (sr >> shift) & 0xFF


class SC95F:
    def __init__(self, jt: CJtag):
        self.jt = jt
        self.id16 = None
        self.last_status: list[tuple[int, int]] = []

    # --- connect (FUN_080082dc, FUN_0800824c, FUN_0800b16c) -----------------------------------
    def read_tap_id(self, ir: int = 0xE) -> int:
        """FUN_080123d4: IR 0xE (0x1 for the 0xDE variant), 16-bit DR."""
        self.jt.ir(ir)
        sr = self.jt.dr(0, 16, post=1)
        return (sr >> 15) & 0xFFFF

    def enter(self, tries: int = 20) -> int:
        """FUN_080082dc: activate cJTAG and wait for a TAP ID of 0xC9xx or 0xDExx (the firmware's
        flag 0x2000000f selects the variant: C9 -> IR 0xE/3, DE -> IR 1/6). Returns the ID or raises."""
        jt = self.jt
        jt.reset_escape()
        seen = set()
        for _ in range(tries):
            jt.activate(0xC)
            tid = self.read_tap_id(0xE)   # flag is still 1 during the attempts
            seen.add(tid)
            if tid >> 8 in (0xC9, 0xDE):
                break
        else:
            ids = ", ".join(f"{t:#06x}" for t in sorted(seen))
            raise TargetError(f"no 0xC9xx/0xDExx TAP ID (read: {ids}); not in programming mode")
        self.c9 = tid >> 8 == 0xC9
        jt.tap_reset()
        tid2 = self.read_tap_id(0xE if self.c9 else 0x1)
        if tid2 >> 8 != (0xC9 if self.c9 else 0xDE):
            raise TargetError(f"TAP ID changed after reset: {tid:#06x} -> {tid2:#06x}")
        # FUN_08013294
        jt.ir(10)
        jt.dr(0x80, 8, post=1)
        jt.ir(3 if self.c9 else 6)
        self.id16 = tid2
        return tid2

    def read_signature(self) -> bytes:
        """FUN_08012390: command A1 -> 3 bytes, expected b'MTP' (firmware compares 0x004D5450)."""
        jt = self.jt
        jt.dr_enter()
        jt.byte(0xA1)
        jt.byte(0)
        jt.byte(0)
        jt.byte(0, post=1, exit_on_last=True)
        sr = jt.sr
        jt.dr_exit()
        # 33 cells shifted; bytes = cells 8..15, 16..23, 24..31
        return bytes(_bytes_of(sr, c, 33) for c in (8, 16, 24))

    def cmd_b(self, cmd: int, arg: int):
        """FUN_080133a6 / 080133c6 / 08013c44 / 08013c64 / 08013c84 / 08013ca6 / 08013cc8:
        Shift-DR, <cmd> 00 <arg>, exit."""
        jt = self.jt
        jt.dr_enter()
        jt.byte(cmd)
        jt.byte(0)
        jt.byte(arg, post=1, exit_on_last=True)
        jt.dr_exit()

    def connect(self) -> dict:
        """Whole connect flow after power-up, minus the chip-ID compare against the PC database."""
        tid = self.enter()
        time.sleep(0.15)          # FUN_080074e8(100)
        sig = self.read_signature()
        if sig != b"MTP":
            raise TargetError(f"bad signature {sig!r} (TAP ID {tid:#06x})")
        self.cmd_b(0xB1, 0x55)    # FUN_080133a6
        time.sleep(0.02)
        return {"tap_id": tid, "signature": sig}

    def write_enable(self, on: bool):
        """FUN_08013c64 (B4 00 AA) / FUN_08013c44 (B4 00 00)."""
        self.cmd_b(0xB4, 0xAA if on else 0x00)

    # --- memory read (FUN_08013d60, family 'D', param_1 = 0xff) -------------------------------
    def read(self, space: int, addr: int, length: int) -> bytes:
        jt = self.jt
        nwords = (length + 3) // 4
        jt.dr_enter()
        for b in (0xD3, space, (addr >> 8) & 0xFF, addr & 0xFF):
            jt.byte(b)
        sr = jt.sr
        if ((sr >> 16) & 0xFF) != space or (sr & 0xFFFF) != 0xD300:
            jt.cell(0, 0)
            jt.tms(1, 0)          # leaves the TAP in Pause-DR like the firmware
            raise TargetError(f"read: no echo (sr={sr:#010x})")
        out = bytearray()
        self.last_status = []
        for w in range(nwords):
            for _ in range(3):
                jt.byte(0)
            jt.byte(0, post=1)
            word = jt.sr_snap     # cells 0..31 of this word
            ok1 = jt.sr >> 31     # 33rd cell must be 1
            ok2 = jt.cell(0, 0)   # then 0
            jt.cell(0, 1)         # -> Exit1-DR
            # The firmware flags ok1 == 0 or ok2 == 1 as an error, but on the bench ok1 tracks whether
            # the word is blank (1) or holds data (0), also where read protection masks it to ff.
            self.last_status.append((ok1, ok2))
            out += word.to_bytes(4, "little")
            if w != nwords - 1:
                jt.pause_resume()
        jt.dr_exit()
        return bytes(out[:length])

    # --- erase (FUN_080133e8, family 'D', [7]=0) -----------------------------------------------
    def erase(self, space: int | None, addr: int = 0):
        """space=None: mass erase (C9). Otherwise sector erase (C6) of the sector containing addr."""
        jt = self.jt
        mass = space is None
        self.cmd_b(0xBE, 0x3C)
        jt.dr_enter()
        cmd = 0xC9 if mass else 0xC6
        sp = 0 if mass else space
        ah, al = (addr >> 8) & 0xFF, addr & 0xFF
        for b in (cmd, sp, ah, al, 0):
            jt.byte(b)
        expect = cmd | sp << 8 | ah << 16 | al << 24
        if jt.sr != expect:
            jt.cell(0, 1)
            jt.dr_exit()
            raise TargetError(f"erase: no echo (sr={jt.sr:#010x}, want {expect:#010x})")
        sleep_us(2000 if jt.slow else 500)
        jt.byte(0, post=1, exit_on_last=True)
        time.sleep(0.2 if mass else 0.02)     # firmware ~25-35 ms / ~1.5 ms
        jt.io.dio(1)
        jt.pulse()                            # -> Update-DR
        sleep_us(500)
        jt.io.dio(0)
        jt.pulse()                            # -> RTI
        if jt.slow:
            sleep_us(1000)
        jt.idle_low()
        self.cmd_b(0xBE, 0x00)

    # --- program (FUN_0801353c, family 'D', [7]=0) ---------------------------------------------
    def program(self, space: int, addr: int, data: bytes):
        """Program up to one 128-byte chunk (firmware always uses 0x80). Needs write_enable(True)."""
        jt = self.jt
        n = len(data)
        if not 1 <= n <= 0x80:
            raise ValueError("chunk must be 1..128 bytes")
        jt.dr_enter()
        for b in (0xC1, space, (addr >> 8) & 0xFF, addr & 0xFF):
            jt.byte(b)
        sr = jt.sr
        if ((sr >> 16) & 0xFF) != space or (sr & 0xFFFF) != 0xC100:
            jt.cell(0, 0)
            jt.tms(1, 0)
            raise TargetError(f"program: no echo (sr={sr:#010x})")
        jt.byte(data[0])
        if jt.slow:
            sleep_us(20)
        for k in range(1, n + 1):
            if k < n:
                jt.write9(data[k], first=(k == 1))
            else:
                jt.byte(0, post=1)
            jt.cell(0, 1, sample=False, fast=True)  # FUN_080148ec -> Exit1-DR
            if k != n:
                jt.pause_resume()
        jt.dr_exit()

    # --- high-level write (mirrors the dongle's per-sector order, FUN_080086fc) -----------------
    def write_region(self, space: int, addr: int, data: bytes, *, do_erase: bool = True,
                     verify: bool = True, sector: int = 512,
                     progress=None) -> tuple[bool, bytes] | tuple[None, None]:
        """Erase the covered sectors, program `data` in 128-byte chunks, optionally read back and compare.

        Order matches the firmware: write-disable, erase, write-enable, program, write-disable. `addr` and
        `len(data)` need no particular alignment; erase rounds out to whole `sector`s, so bytes in a touched
        sector but outside `data` are erased to 0xFF. Returns (ok, readback) when verify, else (None, None).
        """
        if do_erase:
            self.write_enable(False)
            first = addr - (addr % sector)
            for s in range(first, addr + len(data), sector):
                self.erase(space, s)
                if progress:
                    progress("erase", s, addr + len(data))
        self.write_enable(True)
        for off in range(0, len(data), 0x80):
            self.program(space, addr + off, data[off:off + 0x80])
            if progress:
                progress("program", addr + off, addr + len(data))
        self.write_enable(False)
        if verify:
            rb = self.read(space, addr, len(data))
            return rb == data, rb
        return None, None
