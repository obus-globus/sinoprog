"""sinoprog command line. Read-only commands first: id, dump. Writing (erase/program) is gated behind --i-know."""
from __future__ import annotations

import argparse
import sys
import time

from .cjtag import CJtag
from .image import load_image
from .power import CommandPower, GpioPower, ManualPower, NoPower
from .target import SPACE_CODE, SPACE_INFO, SC95F, TargetError
from .wire import GpiodBackend, TraceBackend


def make(args):
    if args.dry_run:
        io = TraceBackend()
    else:
        io = GpiodBackend(args.clk, args.dio, vdd=args.vdd_pin, sense=args.sense_pin,
                          chip=args.gpiochip, vdd_active_low=args.vdd_active_low)
    power = {
        "none": lambda: NoPower(),
        "gpio": lambda: GpioPower(io),
        "command": lambda: CommandPower(args.power_on_cmd, args.power_off_cmd),
        "manual": lambda: ManualPower(io),
    }[args.power]()
    jt = CJtag(io, half_period_us=args.half_period_us, slow_flag=True)
    return io, power, SC95F(jt)


def power_cycle_connect(io, power, tgt: SC95F, args) -> dict:
    last = None
    for delay_ms in args.entry_delays_ms:
        if args.power != "none":
            io.lines_drive_low()       # dongle holds tCK/tDIO low (open-drain) across power-up
            power.off()
            time.sleep(args.off_s)
            power.on()
            time.sleep(delay_ms / 1000)
        try:
            info = tgt.connect()
            info["entry_delay_ms"] = delay_ms
            return info
        except TargetError as e:
            last = e
            print(f"entry after {delay_ms} ms failed: {e}", file=sys.stderr)
    raise last


def main(argv=None):
    p = argparse.ArgumentParser(prog="sinoprog")
    p.add_argument("--clk", type=int, default=18, help="BCM GPIO for tCK")
    p.add_argument("--dio", type=int, default=24, help="BCM GPIO for tDIO")
    p.add_argument("--gpiochip", default="/dev/gpiochip0")
    p.add_argument("--power", choices=["none", "gpio", "command", "manual"], default="gpio",
                   help="how the target is power-cycled (default gpio)")
    p.add_argument("--vdd-pin", type=int, help="gpio power: GPIO driving the MOSFET gate / load-switch enable")
    p.add_argument("--vdd-active-low", action="store_true",
                   help="gpio power: GPIO low = target ON (for a high-side P-FET gated straight off the pin)")
    p.add_argument("--power-on-cmd", help="command power: shell command that restores target power")
    p.add_argument("--power-off-cmd", help="command power: shell command that cuts target power")
    p.add_argument("--sense-pin", type=int, help="manual power: GPIO that reads the target rail (through a divider)")
    p.add_argument("--off-s", type=float, default=0.5)
    p.add_argument("--entry-delays-ms", type=lambda s: [int(x) for x in s.split(",")], default=[60, 20, 5, 150])
    p.add_argument("--half-period-us", type=float, default=0.0)
    p.add_argument("--dry-run", action="store_true", help="no hardware; print wire trace stats")
    hexint = lambda s: int(s, 0)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("id")
    d = sub.add_parser("dump", help="read memory to a file")
    d.add_argument("--space", type=hexint, default=SPACE_CODE)
    d.add_argument("--addr", type=hexint, default=0)
    d.add_argument("--len", type=hexint, default=0x8000)
    d.add_argument("out")

    e = sub.add_parser("erase", help="erase flash (destructive)")
    e.add_argument("--space", type=hexint, default=SPACE_CODE)
    e.add_argument("--addr", type=hexint, help="sector to erase; omit for a full mass erase")
    e.add_argument("--yes", action="store_true", help="required: confirm the erase")

    w = sub.add_parser("write", help="program a .bin or .hex file to flash (destructive)")
    w.add_argument("file")
    w.add_argument("--space", type=hexint, default=SPACE_CODE)
    w.add_argument("--addr", type=hexint, help="target address; default 0 for .bin, the file's base for .hex")
    w.add_argument("--no-erase", action="store_true", help="skip erasing the covered sectors first")
    w.add_argument("--no-verify", action="store_true", help="skip reading back and comparing after")
    w.add_argument("--yes", action="store_true", help="required: confirm the write")

    v = sub.add_parser("verify", help="read back and compare a .bin or .hex file (non-destructive)")
    v.add_argument("file")
    v.add_argument("--space", type=hexint, default=SPACE_CODE)
    v.add_argument("--addr", type=hexint)
    args = p.parse_args(argv)

    # Pre-flight: fail before touching power or the chip if the request is unsafe or the file is bad.
    if args.cmd == "erase" and not args.yes:
        p.error("erase is destructive. Pass --yes to confirm (factory firmware is lost)")
    if args.cmd == "write" and not args.yes:
        p.error("write is destructive. Pass --yes to confirm (overwrites flash)")
    image = None
    if args.cmd in ("write", "verify"):
        try:
            base, data = load_image(args.file)
        except (OSError, ValueError) as e:
            p.error(str(e))
        image = (args.addr if args.addr is not None else base, data)

    try:
        io, power, tgt = make(args)
    except RuntimeError as e:
        p.error(str(e))   # clean "sinoprog: error: ..." + exit 2, no traceback
    try:
        info = power_cycle_connect(io, power, tgt, args)
        print(f"TAP ID {info['tap_id']:#06x}  signature {info['signature']!r}  (entry delay {info['entry_delay_ms']} ms)")
        if args.cmd == "id":
            # Firmware reads the chip ID at IFB <n> + 0x18 (n from the PC database, likely 0 or 0x200),
            # so show both regions rather than guess.
            for base in (0x000, 0x200):
                blk = tgt.read(SPACE_INFO, base, 0x40)
                for o in range(0, 0x40, 16):
                    print(f"IFB {base + o:#05x}: {blk[o:o + 16].hex(' ')}")
        elif args.cmd == "dump":
            data, status = bytearray(), []
            step = 0x100
            for a in range(args.addr, args.addr + args.len, step):
                data += tgt.read(args.space, a, min(step, args.addr + args.len - a))
                status += tgt.last_status
                print(f"\r{a - args.addr + step:#x}/{args.len:#x}", end="", file=sys.stderr)
            print(file=sys.stderr)
            with open(args.out, "wb") as f:
                f.write(data)
            with open(args.out + ".status", "w") as f:
                f.write("".join("." if s1 else "#" for s1, _ in status) + "\n")
            print(f"wrote {len(data)} bytes to {args.out} (+ .status: per word, # = holds data, . = blank)")
        elif args.cmd == "erase":
            if args.addr is None:
                tgt.erase(None)
                print("mass erase done")
            else:
                tgt.erase(args.space, args.addr)
                print(f"erased sector at {args.addr:#06x} (space {args.space:#04x})")
        elif args.cmd == "write":
            addr, data = image
            print(f"writing {len(data)} bytes to space {args.space:#04x} @ {addr:#06x} "
                  f"(erase={not args.no_erase}, verify={not args.no_verify})")
            def prog(stage, a, end):
                print(f"\r{stage} {a - addr:#x}/{end - addr:#x}", end="", file=sys.stderr)
            ok, rb = tgt.write_region(args.space, addr, data, do_erase=not args.no_erase,
                                      verify=not args.no_verify, progress=prog)
            print(file=sys.stderr)
            if ok is None:
                print("write done (not verified)")
            elif ok:
                print("write done and verified")
            else:
                first = next((i for i in range(len(data)) if rb[i] != data[i]), 0)
                raise TargetError(f"verify failed at +{first:#x}: wrote {data[first]:#04x}, "
                                  f"read {rb[first]:#04x}" + ("  (chip may be read-protected)"
                                  if set(rb) == {0xFF} else ""))
        elif args.cmd == "verify":
            addr, data = image
            rb = tgt.read(args.space, addr, len(data))
            if rb == data:
                print(f"verify ok: {len(data)} bytes match at {addr:#06x}")
            else:
                first = next(i for i in range(len(data)) if rb[i] != data[i])
                raise TargetError(f"verify failed at +{first:#x}: file {data[first]:#04x}, "
                                  f"read {rb[first]:#04x}" + ("  (chip may be read-protected)"
                                  if set(rb) == {0xFF} else ""))
    finally:
        if isinstance(io, TraceBackend):
            print(f"dry run: {len(io.events)} wire events; first 120: {' '.join(io.events[:120])}")
        io.close()


if __name__ == "__main__":
    main()
