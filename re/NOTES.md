# SC LINK V3.40 firmware RE notes (working notes)

Image: re/sclink_v340.bin, load 0x08005000 (bootloader below), STM32F103-class @72 MHz.
Decompile: re/sclink_v340_r.c (literal pools resolved), disasm: re/sclink_v340.dis. tools/fn.sh <addr> prints a function.

## Pins
- PA9  = tCK (ODR bit 9; bit-band 0x422101a4)
- PA10 = tDIO (ODR bit 10; bit-band 0x422101a8). CRH nibble 8-11: 0x3 = push-pull out, 0x4 = floating in.
- PB7 toggled in target-detect (FUN_0800c52c), ADC reads via FUN_0800cba0 (VDD sense).

## Wire primitives (FUN_0801779c..0801785c)
CL0=CLK low (no delay) 779c, CH0=CLK high 77d0, CH=77e0/CL=77b0 (with optional delays), D0=7838, D1=784c,
IN=7880 (release DIO), OUT=785c (drive DIO low).

## Protocol = IEEE 1149.7 cJTAG, OScan1-like
- Escape: CLK high, toggle DIO n times (FUN_08011d5e(n)): 8 = reset, 6 = selection. Then DIO=0, CLK=0.
- TMS-only steps (outside shift): DIO=TMS, one CLK pulse.
- Shift cell (3 clocks): DIO=TDI, pulse; DIO=TMS, CLK high, release DIO, CLK low; CLK high, sample DIO (TDO), CLK low; drive DIO low.
- IR scan FUN_0801316a(post, nbits, data, pre): TMS 1,1,0,0 -> Shift-IR; pre cells TDI=1; data LSB first, TMS=1 on last if post==0;
  post cells TDI=1, TMS=1 on last; then TMS 1 (Update), TMS 0 (RTI); CLK low, DIO low.
- DR scan FUN_08012fe0(post, nbits, data, pre): FUN_08013138 = TMS 1,0,0 -> Shift-DR; pre cells TDI=0; data; post cells TDI=0;
  TDO shifted into 0x20000014 from bit31 down (>>1, then +0x80000000 if TDO). Exit FUN_08013100: TMS 1, [60us if flag], TMS 0.
- Used as IR 4 bits + 3 post bypass bits, DR + 1 post bit.

## Connect (core 0xCD; SC95F7572 type byte 0x8C -> core 0xCD, family 0x44)
FUN_080107cc -> power/detect -> FUN_0800b16c:
1. FUN_080082dc(2): FUN_08008524 (CLK out low, DIO out, reset escape(8), ~10 short delays, 1 clock),
   then up to 20x FUN_0800824c: selection escape(6); 4-bit 0xC (OAC); 4-bit 0xC (EC); FUN_08011d14(12) (CP-ish);
   CLK low DIO low; read ID FUN_080123d4 = IR 0xE (or 1), DR 16 bits -> expect high byte 0xC9 (or 0xDE).
   Low byte -> family via FUN_0800592c(...,2). Then FUN_08013294: IR 10, DR 8 bits 0x80, IR 3 (or 6).
2. wait 100 ms; FUN_08012390: Shift-DR, byte cmd 0xA1, 0, 0, read -> 24-bit ID must be 0x004D5450 ("PTM").
3. FUN_080133a6: cmd 0xB1, 0x00, 0x55.
4. wait 10 ms; FUN_0800db70(key[4]) key = ascii-hex pairs from config+0x10 (PC-supplied).
Byte-command layer FUN_08014014(post, byte, flags, pre) (fast bit-banged cells, BSRR writes).
Chip type byte = config+0x1b; config+0x18..0x1f appears to equal PDTtable.ICInformation.

## Byte commands (Shift-DR, IR=3; target echoes each byte one byte late)
- A1 00 00 00 -> "MTP" signature; B1 00 55 after connect; B4 00 AA write enable / B4 00 00 disable;
  BE 00 3C before erase / BE 00 00 after.
- D3 <space> <aH> <aL>, then per 32-bit word: 33 cells (data = cells 0..31 LSB first, cell 33 must be 1),
  1 cell must read 0, 1 cell TMS=1, then Pause/Exit2/Shift (TMS 0,1,0) between words.
- C1 <space> <aH> <aL> <b0>, then per byte k=1..n-1: 9 write-only cells, exit cell, pause/resume; final dummy 9 cells.
- C6 <space> <aH> <aL> 00 sector erase, C9 00 .. mass erase; byte 00 + exit, wait (~1.5 / ~30 ms), Update, RTI.
- Spaces: 00 APROM, F1 IFB (chip ID at <n>+0x18, options), 02 second array (EEPROM?).
- Sector write as the firmware does it (FUN_080086fc): B4 00 00, C6 erase, B4 00 AA, C1 x 128-byte chunks, B4 00 00.

## Bench results (2026-12-08, SC95F7572X)
- Entry: needs a real power-off (3 s; 0.5 s doesn't discharge the board), answers 5 ms after power-on,
  not at >= 20 ms. TAP ID 0xDE8C -> the firmware's "DE" variant (flag 0x2000000f = 0: IR 1 for the ID,
  IR 6 after init instead of 3). Signature "MTP" OK.
- Read status: cell 33 is 1 for blank words and 0 for words with data, also when read protection masks
  the data to ff (firmware counts 0 as an error; it isn't one here). Cell 34 always 0.
- IFB: chip ID at 0x38 ("95 F7 57 20"), so the firmware's base at 0x200001e8 = 0x20 for this part.
  0x20-0x5F repeated at 0x60 (two copies of a record, 5A96 / 55AA markers); 0x200-0x3FF mirrors 0x000.
- APROM 0x0000-0x21FF and 0x7000-0x7BFF hold data, EEPROM (space 02, 6 KB) full; all read back ff (protected).
