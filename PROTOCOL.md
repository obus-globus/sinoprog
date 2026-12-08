# SC95F programming protocol

Reverse-engineered from the SC LINK V3.40 dongle firmware (`re/sclink_v340.bin`, load 0x08005000).
Function addresses below refer to that image. `re/NOTES.md` has the raw working notes; this file is the
organized reference.

Two layers ride on the same two wires:

1. The **high-level command set** (bytes `A1`, `B1`, `B4`, `C1`, `C6`, `C9`, `D3`, ...). Signature,
   write-enable, erase, program, read. This is what `sinoprog` implements.
2. The **low-level debug engine** (raw 8-bit shifts carrying sub-opcodes). Reads and writes the chip's
   internal registers, including the Customer Option bytes. `sinoprog` does not implement this yet.

## 1. Wire layer (cJTAG / IEEE 1149.7, OScan1)

Pins: tCK and tDIO. Everything is bit-banged.

- A data bit is one **3-clock cell**: host drives TDI, host drives TMS, chip drives TDO. LSB first.
- Outside the shift states the JTAG state machine is walked one clock per step, DIO carrying TMS.
- **Escape sequences** (CLK held high, DIO toggled N times): 8 toggles = reset, 6 = selection.
- Activation after an escape: two 4-bit codes (OAC = 0xC, EC = 0xC) then a check packet.

Implemented in `sinoprog/cjtag.py` (`escape`, `cell`, `ir`, `dr`, `byte`, `write9`).

## 2. Entry

Only works right after a clean power-up, and only if the chip's DISJTG option is "Normal". Sequence
(`SC95F.enter`, firmware `FUN_080082dc`):

1. Reset escape, short delay, one clock.
2. Up to 20 times: selection escape, activate (0xC, 0xC), check packet, read TAP ID (IR 0xE, 16-bit DR).
   Stop when the ID high byte is `0xC9` or `0xDE`.
3. TAP reset, re-read the ID.
4. Instruction setup: IR 10, DR 0x80 (8-bit), then IR 3 (for the `0xC9` variant) or IR 6 (`0xDE`).
5. Command `A1` must return the 3-byte signature `MTP`. Then `B1 00 55`.

The `0xC9` vs `0xDE` split is the firmware's flag `0x2000000f`: it selects IR 0xE/3 or IR 1/6. The
SC95F7572X tested answered `0xDE8C`.

## 3. High-level command set

All commands run inside Shift-DR after entry (IR already set). Bytes go LSB first; the chip **echoes each
byte one byte late**, and that echo is the acknowledgement. Implemented in `sinoprog/target.py`.

```
A1 00 00 00                 read signature, returns "MTP"
B1 00 55                    post-entry handshake
B4 00 AA                    write enable
B4 00 00                    write disable
BE 00 3C                    arm before erase
BE 00 00                    disarm after erase
D3 <sp> <aH> <aL>           read memory (then 32-bit words; status bit after each word)
C1 <sp> <aH> <aL> <b0>...   program (128-byte chunks; needs write enable)
C6 <sp> <aH> <aL> 00        erase the 512-byte sector at the address
C9 00 00 00 00              mass erase
BF 00 <x>                   seen in erase framing (FUN_08013c84)
B9 / BA                     seen in the connect/aux path (FUN_08013ca6 / FUN_08013cc8)
```

`<sp>` is the memory space:

```
0x00   APROM, main flash, 32 KB
0x02   second array, probably the 6 KB EEPROM (unconfirmed)
0xF1   IFB / info block: chip ID, Customer Option bytes
```

### Read (`D3`, FUN_08013d60)

After the 4 header bytes, for each 32-bit word: shift 3 dummy bytes + 1 byte, read the word out of the
TDO shift register, then two status cells. Cell 33 is 1 for a blank/all-ones word and 0 for a word that
holds data (it stays 0 under read protection too, where the data itself reads `ff`). Cell 34 is 0.
`sinoprog` exposes this status as the `.status` map in `dump`.

### Program (`C1`, FUN_0801353c)

After the header, the first data byte, then each further byte as a 9-cell write, with the last byte and a
trailing dummy ending the chunk. Family 'D' uses 128-byte chunks.

### Erase (`C6` sector / `C9` mass, FUN_080133e8)

`BE 00 3C` to arm, the erase command (echo-checked), a wait, then `BE 00 00`. Sector = 512 bytes.

### Sector write, as the dongle sequences it (FUN_080086fc)

`B4 00 00` (disable), `C6` erase the sector, `B4 00 AA` (enable), `C1` program the 128-byte chunks,
`B4 00 00` (disable), read back with `D3`. `sinoprog`'s `write_region` follows this order.

## 4. Low-level debug engine (not implemented in sinoprog)

A second command channel reaches the chip's internal registers. It uses raw 8-bit DR shifts
(`FUN_08012fe0(post, 8, value, pre)`) that carry a value plus a **sub-opcode**:

```
0x08   select group / register bank
0x15   latch an index (register address)   -> like the datasheet's OPINX
0x16   write data                          -> like OPREG
0x17   read data
0x13   latch a memory address (FUN_08012842)
0x1e   command channel (FUN_08012a74)
0x0b 0x0c 0x0d 0x0e   engine sub-commands (FUN_08012482 / _08012404 / _08012458 / _0801242e)
```

### Register write (FUN_08012790(group, reg, val))

Shift `group` (op 0x08), `reg` (op 0x15), `val` (op 0x16). For group 2 it also sends a high address byte.

### Register read (FUN_08012504(group, reg, count))

Shift `group` (op 0x08), `reg` (op 0x15), then `count` times: op 0x17, read the byte from TDO.

### Sub-opcode map (confidence: high for the ones with multiple consistent uses)

The third byte of each engine triplet `(0x00, value, OPCODE)` is the opcode:

```
0x08   select group / register bank (group 3 = the FFH SFR page)
0x13   latch a memory address (FUN_08012842 sends addr-hi, addr-lo, 0x13)
0x15   latch a register index (the OPINX-style address)
0x16   write data to the latched register (OPREG-style)
0x17   read data from the latched register
```

Single-byte engine mode commands `(X, 0, 0)`, X = 0x0B / 0x0C / 0x0D / 0x0E (FUN_08012482 / _08012404
/ _08012458 / _0801242e): enter/leave the engine sub-modes used around option and memory access. There is
also a wider command channel `FUN_08012a74` = `FUN_08012fe0(0, 0x1E, value, 1)` used by the download/commit
helpers (FUN_08012934 etc.); its exact framing is only partly mapped.

### Customer Option and engine registers

The option bytes (datasheet OP_CTM0 = C1H@FFH, OP_CTM1 = C2H@FFH) are reached through engine registers on
group 3:

```
reg 0xFE   select the Customer Option address (0xC1 = OP_CTM0, 0xC2 = OP_CTM1)
reg 0xFF   that option's data (read via 0x17, write via 0x16)
reg 0xEF   write 1 to commit the option update, then wait ~40 units (FUN_08007506(0x28))
reg 0xFC   index (0..3) for the 4-byte readback port
reg 0xFD   the readback byte at that index (verify / status after a commit; the chip UID when present)
reg 0x83 / 0x85   flash-engine timing config (set to 0x14 / 3 around an access), not options
reg 0x81   a status byte read back after operations
```

Observed in the firmware the engine only ever writes OP_CTM0's clock bits (mask 0x30) this way. The
labelled per-chip options (DISJTG, LVR, IAP range, LDROM size, ...) are IFB bytes and are programmed by
writing the IFB (space 0xF1) during a normal program, not through these volatile engine registers.

### UID / 4-byte readback

`FUN_08012790(3, 0xFC, i)` then `FUN_08012504(3, 0xFD, 1)` for i = 0..3 returns four bytes, assembled
little-endian. This is the post-commit verify/status word; on parts that carry a UID it is the UID. The
chip database lists no UID for the SC95F7572, so for that part this is a status readback, not a serial.

### LDROM

LDROM is addressed by setting the 0x8000 region flag: the firmware tags the area code 0x8002 as LDROM
(FUN_0800b598 sets a flag when the region == 0x8002; APROM is region 0x0000). Programming, erasing and
reading LDROM use the same `C1` / `C6` / `D3` commands as APROM with that region flag in the address/space.
The exact placement of the 0x8000 flag (space byte vs address high bit) is not yet confirmed on hardware,
so LDROM is documented but not wired into sinoprog.

Example from `FUN_08015xxx` (sets the clock/JTAG bits in OP_CTM0):

```
FUN_08012790(3, 0xFE, 0xC1)      # select OP_CTM0
v = FUN_08012504(3, 0xFF, 1)     # read current value
v = (v & ~0x30) | (0x30 if flag else 0)
FUN_08012790(3, 0xFE, 0xC1)      # select OP_CTM0
FUN_08012790(3, 0xFF, v)         # write new value
FUN_08012790(3, 0xEF, 1)         # commit
```

Known OP_CTM bit meanings (datasheet, SC95F857x family):

```
OP_CTM0 (C1H):  [7] ENWDT  [6] ENXTL  [5:4] SCLK  [3] DISRST  [2] DISLVR  [1:0] LVRS
OP_CTM1 (C2H):  [7:6] VREFS  [5] OP_BL  [4] DISJTG  [3:2] IAPS  [1:0] LDSIZE
```

`DISJTG = 1` turns the JTAG programming port off (production setting; then entry needs a full power cycle).

## 5. Security / read protection: status

The read-protect ("安全加密") setting is what the vendor tool exposes as an "encryption" checkbox, and it
is what makes the tested chip read back `ff`. It is **not** one of the labelled OPTION bits above; the
datasheet treats it as a separate security feature.

What is known:

1. The PC software calls it "ROM Encrypt" (APROM) and "EEPROMEncrypt" (EEPROM); a protected chip reports
   "encrypted and unreadable", which matches the tested part. Rewriting an encrypted chip force-erases
   APROM+LDROM first; the only clear is disable-encrypt + reprogram (datasheet 5.8).
2. The command path in the dongle is identified: the PC's program-setup command (dispatcher case 0x10)
   carries a sub-code; sub-code 0x10 with argument 0x55 runs FUN_08015a2c (APROM encrypt) and 0xAA runs
   FUN_080159d4 (EEPROM encrypt). Both route through the dongle's offline-slot / USB-response layer
   (FUN_08010618 / FUN_08010504), so the actual bit is applied inside the program sequence, not as a
   single isolated register write.
3. The exact chip-side register/bit for read protection is **still not isolated**. It is not a labelled
   OP_CTM bit and the datasheet names none (5.8 defers to the tool).

What is needed to pin it down safely:

- A USB capture (USBPcap + Wireshark) of the vendor tool programming a chip twice, once with "ROM Encrypt"
  off and once on, then diff the traffic. That names the exact command and value with no guessing. This is
  the reliable route and is cheaper than fully tracing the dongle's offline/USB layer.

This is deliberately **not** implemented in `sinoprog`. A wrong option/security write can lock the
programmer out (DISJTG) or set irreversible read protection (only a mass erase clears it). No `protect`
command will ship until the exact sequence is confirmed against a capture.

## 6. Feature list

Implemented in `sinoprog` and cross-checked against the dongle in emulation (`tools/emu.py`):

```
enter / signature        working, hardware-tested
read (D3)                working, hardware-tested
dump + per-word status   working, hardware-tested
erase (sector / mass)    emulator-verified, not hardware-tested
program (C1)             emulator-verified, not hardware-tested
write_region (full flow) composed from the above, not hardware-tested
verify                   working (uses read)
```

Known from the firmware, not implemented:

```
Customer Option read/write   mechanism documented (section 4), not coded
read protection / security   mechanism known, exact bit not identified (section 5)
reset-pin / DISJTG config    same option path, same caution
LDROM programming            commands present (e.g. start-from-LDROM); not wired up
UID / 4-byte readback        regs 0xFC/0xFD seen; not wired up
offline / multi-code jobs    dongle feature, out of scope for a Pi host
```
