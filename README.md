# sinoprog, a Raspberry Pi programmer for the SinOne SC95F

Flash SinOne SC95F (8051) MCUs from a Raspberry Pi over the chip's 2-wire port (tCK / tDIO). No SC LINK
dongle needed. The protocol was reverse-engineered from the dongle's own firmware (SC LINK V3.40, which
SinOne ships unencrypted on socmcu.com; it is plain STM32F103 code).

Built and tested on the SC95F7572X (20-pin TSSOP). Other SC95F parts should work once their flash size
and option layout are filled in.

## Quick start

1. Wire tCK, tDIO, GND, and a switchable VDD (see [Wiring](#wiring) and [Powering](#powering-the-target)).
2. Run it with uv (no install step; pulls `gpiod` automatically on the Pi):

```
uvx --from git+https://github.com/obus-globus/sinoprog sinoprog \
  --power gpio --vdd-pin 25 --vdd-active-low --off-s 3 --entry-delays-ms 5,3,8 id
```

You should get a TAP ID (`0xC9xx` or `0xDExx`) and the signature `MTP`. If you do, the Pi is talking to
the chip. See [Run it](#run-it) for shorter ways once it is installed.

## Status: read works, write is held back

Working: entry, chip ID, reading. The SC95F7572X answered `0xDE8C` / `MTP`, and its info block reads
cleanly (chip ID `95 F7 57 20` at IFB 0x38).

That chip's flash is read-protected, so APROM and EEPROM read back as `ff`. A per-word status bit still
shows which words are used (program in APROM 0x0000 to 0x21FF and 0x7000 to 0x7BFF, EEPROM full), but not
the contents. A chip without the security option set reads normally.

Write support (`erase`, `write`, `verify`) is implemented and gated behind `--yes`. The low-level erase and
program match the dongle in emulation, but the full write path has not yet been run on hardware, so treat
it as untested. Writing option bytes is deliberately not implemented: it is the way to lock or brick a chip
and has not been reverse-engineered safely.

## Wiring

Four connections. tCK and tDIO are also the chip's UART0 pins (tCK = P1.2, tDIO = P1.3), so on a board
they often sit on a header. On the tested sensor that was a `VCC TX0 GND RX0` row, with RX0 = tCK and
TX0 = tDIO.

```
Chip signal     Pi (default pins)
tCK  (P1.2)     GPIO18   --clk 18
tDIO (P1.3)     GPIO24   --dio 24
GND             any GND pin
VDD             switched supply, see Powering
```

Watch out for:

1. Pi GPIO is 3.3 V only. Never put more than 3.3 V on the target while it is wired to the Pi. The chip
   itself runs from 2.0 to 5.5 V.
2. A 470 Ω resistor in series on each signal protects against two outputs fighting. Reading does not need it.
3. If tCK or tDIO are shared with other on-board functions, make sure nothing else drives them while
   programming.

## Powering the target

Entry only happens right after a clean power-up, so the tool has to switch VDD itself. Pick one of these.

### GPIO plus a MOSFET (no extra instruments), the default

A GPIO pin cannot power a whole board (about 16 mA at most), so it gates a high-side P-channel MOSFET
(AO3401, DMG3415) or a load-switch board. High-side switching keeps the target ground common with the
Pi, which tCK and tDIO need.

```
        +3.3V ----+----[ S ]
                  |      P-FET (e.g. AO3401)   100k from gate to source
                100k    [ D ]--- target VDD
                  |      |
  GPIO --[1k]-----+------+  gate
```

With the gate driven straight off the pin, GPIO low means on, so use `--vdd-active-low`:

```
sinoprog --power gpio --vdd-pin 25 --vdd-active-low --off-s 3 --entry-delays-ms 5,3,8 id
```

`+3.3V` can be the Pi's 3V3 rail, or a separate 3.0 to 3.3 V supply if the rail browns out. A load-switch
IC with an active-high enable also works: wire its enable to the GPIO and drop `--vdd-active-low`.

### External supply or switch

`--power command` runs two shell commands you give it, one to cut power and one to restore it. Anything you
can control from a command line works: a bench supply's CLI, a USB relay, a smart plug, and so on.

```
sinoprog --power command \
  --power-off-cmd 'my-supply off' --power-on-cmd 'my-supply on' \
  --off-s 3 --entry-delays-ms 5,3,8 id
```

The commands run through the shell, so redirection like `echo on > /path/cmdfile` is fine. Each command
must exit once the change has taken effect.

### Manual

`--power manual` prompts you to switch power yourself. The Pi watches `--sense-pin` (the target rail
through a divider) and starts the handshake as soon as the rail comes up.

## Commands

```
sinoprog [options] id
sinoprog [options] dump [--space S] [--addr A] [--len N] OUT.bin
```

`id` power-cycles the target, runs the handshake, confirms `MTP`, and prints the info block. The chip ID
is at 0x38.

`dump` reads memory to a file, 256 bytes at a time, and writes `OUT.bin.status` alongside it: one
character per word, `#` where the word holds data and `.` where it is blank. That status still works on a
protected chip, where the data itself reads `ff`. Spaces:

1. `--space 0x00` (default): main flash (APROM), 32 KB, so `--len` defaults to 0x8000.
2. `--space 0xF1`: info block, chip ID and option bytes.
3. `--space 0x02`: second array, probably the 6 KB EEPROM (not confirmed).

Examples:

```
sinoprog id
sinoprog dump factory_aprom.bin               # back up main flash
sinoprog dump --space 0xF1 --len 0x400 ifb.bin
sinoprog --dry-run --power none id            # no hardware: print a wire-event trace
```

### Writing (destructive, needs --yes)

These change the chip. Each refuses to run without `--yes`, and that check happens before the tool powers
or touches the target. The write path is emulator-verified at the primitive level but not yet hardware
tested, so treat results as unproven.

`erase` wipes flash. No `--addr` means a full mass erase; with `--addr` it erases the one 512-byte sector
containing that address.

`write` programs a `.bin` or `.hex` file. It erases the covered sectors first (unless `--no-erase`),
programs in 128-byte chunks, then reads back and compares (unless `--no-verify`). For `.hex` the target
address comes from the file unless you pass `--addr`.

`verify` reads the chip back and compares it to a file. Non-destructive, no `--yes` needed.

```
sinoprog erase --yes                                  # mass erase
sinoprog erase --addr 0x2000 --yes                    # erase one sector
sinoprog write firmware.hex --yes                     # erase + program + verify
sinoprog write app.bin --addr 0x0000 --no-verify --yes
sinoprog verify firmware.hex
```

Writing option bytes (oscillator, reset pin, read protection, JTAG enable) is not implemented. Those are
how a chip gets locked or bricked, and the sequence has not been reverse-engineered safely.

## Options

```
--clk N               BCM GPIO for tCK (default 18)
--dio N               BCM GPIO for tDIO (default 24)
--gpiochip PATH       default /dev/gpiochip0
--power MODE          power-cycle method (default gpio):
                        gpio    GPIO gates a MOSFET / load switch
                        command run --power-off-cmd / --power-on-cmd (any supply or switch)
                        manual  you plug in power; Pi watches --sense-pin
                        none    no power cycle (only if the chip's DISJTG option = JTAG)
--vdd-pin N           gpio: GPIO driving the MOSFET gate / load-switch enable
--vdd-active-low      gpio: GPIO low = target ON (high-side P-FET off the pin)
--power-off-cmd CMD   command: shell command that cuts target power
--power-on-cmd CMD    command: shell command that restores target power
--sense-pin N         manual: GPIO reading the target rail (through a divider)
--off-s S             power-off time per cycle (default 0.5; tested sensor needed about 3 s to reset)
--entry-delays-ms L   delays after power-on to try, in order (default 60,20,5,150; tested chip: 5,3,8)
--half-period-us F    extra delay per clock half-period (default 0: as fast as Python goes)
--dry-run             no hardware; print the wire-event trace
```

## Run it

Everything uses [uv](https://docs.astral.sh/uv/). `gpiod` installs automatically on Linux. Pick one:

```
# One-off, nothing installed:
uvx --from git+https://github.com/obus-globus/sinoprog sinoprog id

# Install as a tool, then just `sinoprog ...`:
uv tool install git+https://github.com/obus-globus/sinoprog
sinoprog id

# From a checkout (for development):
uv run sinoprog id
```

The examples below use `sinoprog` for short; prefix with `uvx --from ...` or `uv run` to match how you run
it. Whoever runs it needs access to the GPIO character device (`/dev/gpiochip0`, group `gpio`).

## How the protocol works

Full command reference, both protocol layers, and the read-protection findings: [PROTOCOL.md](PROTOCOL.md).


Entry is the awkward part. The chip only accepts programming mode right after power-up, and only when its
DISJTG option is "Normal" (datasheet 5.5.2). The tool holds tCK and tDIO low, cuts and restores power,
waits, and runs the handshake, trying each `--entry-delays-ms` value in turn. For reference, the real
dongle starts about 60 ms after power-on.

The handshake is cJTAG (IEEE 1149.7) on the two wires:

1. Reset escape: CLK high while DIO toggles 8 times.
2. Selection escape: 6 toggles.
3. Activation codes 0xC and 0xC, then a check packet.
4. Read the TAP ID with instruction 0xE. It must come back `0xC9xx` or `0xDExx`.
5. TAP reset, then the instruction setup (IR 10, DR 0x80, IR 3).

After that, command `A1` returns `MTP`, `B1 00 55` follows, and the chip is connected.

Everything after that is command bytes shifted through the JTAG data register. The chip echoes each byte
one byte late, and the tool uses that echo as an acknowledgement:

```
A1 00 00 00                read signature ("MTP")
D3 <space> <addrH> <addrL> read memory, 32-bit words, status bits after each word
C1 <space> <addrH> <addrL> program, byte by byte, 128-byte chunks
C6 <space> <addrH> <addrL> erase the 512-byte sector
C9                         mass erase
B4 00 AA / B4 00 00        write enable / disable
BE 00 3C / BE 00 00        before / after an erase
```

A sector write, in the order the dongle does it: `B4 00 00`, `C6` erase, `B4 00 AA`, `C1` in 128-byte
chunks, `B4 00 00`, then read back with `D3`.

At the lowest level, each data bit is one 3-clock cell (host drives TDI, host drives TMS, chip drives
TDO), sent LSB first. Between the shift states the JTAG state machine is walked one clock per step, with
DIO carrying TMS.

## How it is checked

```
uv run python tools/fetch_firmware.py    # pull SinOne's firmware into re/ (not committed), hash-checked
uv run python tools/emu.py               # must print all PASS
```

`emu.py` runs the dongle firmware in Unicorn and compares its pin activity against sinoprog, every edge.
Rerun it after any change to `cjtag.py` or `target.py`.

Two caveats:

1. It skips delays, so it checks the order of edges, not timing. On hardware the tool waits longer than
   the dongle does.
2. The mode flags for this chip (core 0xCD, family 'D', "slow" flag 1) are inferred from the chip
   database, not confirmed independently.

## What's where

```
sinoprog/cjtag.py     wire layer (escapes, cells, IR/DR scans, byte transfers)
sinoprog/target.py    SC95F operations: enter, signature, read, erase, program, write enable
sinoprog/power.py     power backends (gpio, command, manual, none)
sinoprog/wire.py      pin backends (libgpiod v2, dry-run trace)
sinoprog/image.py     load a firmware image from .bin or Intel HEX
sinoprog/cli.py       command line
tools/emu.py          firmware-vs-port comparison in Unicorn
tools/fetch_firmware.py  download the pinned dongle firmware into re/ (not committed)
tools/decompile.sh    regenerate re/sclink_v340.dis + .c + _r.c from the firmware (Ghidra + objdump)
re/NOTES.md           protocol notes with firmware function addresses
re/sclink_v340.*      firmware + decompile: not committed (SinOne's); fetch_firmware.py then decompile.sh
```
