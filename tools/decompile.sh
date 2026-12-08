#!/bin/sh
# Regenerate the reverse-engineering artifacts in re/ from the dongle firmware image.
#
# The firmware is SinOne's, so neither the image nor its decompile is committed. Run this to recreate
# re/sclink_v340.dis (disassembly) and re/sclink_v340_r.c (decompile, literal pools resolved) locally.
#
#   uv run python tools/fetch_firmware.py   # first, to get re/sclink_v340.bin
#   tools/decompile.sh                       # then this
#
# Needs: Ghidra (set GHIDRA_HOME, or have analyzeHeadless on PATH) and an ARM objdump
# (arm-none-eabi-objdump, or set OBJDUMP). The protocol notes in re/NOTES.md and PROTOCOL.md do not
# depend on this output; it is a convenience for reading the firmware yourself.
set -e

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
root=$(dirname -- "$here")
re="$root/re"
base=0x08005000
img="$re/sclink_v340.bin"

[ -f "$img" ] || { echo "missing $img — run: uv run python tools/fetch_firmware.py" >&2; exit 1; }

# Locate analyzeHeadless.
if [ -n "$GHIDRA_HOME" ]; then
    headless="$GHIDRA_HOME/support/analyzeHeadless"
elif command -v analyzeHeadless >/dev/null 2>&1; then
    headless=$(command -v analyzeHeadless)
elif [ -x /opt/ghidra_12.0.4_PUBLIC/support/analyzeHeadless ]; then
    headless=/opt/ghidra_12.0.4_PUBLIC/support/analyzeHeadless
else
    echo "Ghidra not found: set GHIDRA_HOME or put analyzeHeadless on PATH" >&2; exit 1
fi

objdump=${OBJDUMP:-arm-none-eabi-objdump}
command -v "$objdump" >/dev/null 2>&1 || { echo "ARM objdump not found: set OBJDUMP" >&2; exit 1; }

echo "[1/3] disassembly -> re/sclink_v340.dis"
"$objdump" -D -b binary -m arm -M force-thumb --adjust-vma=$base "$img" > "$re/sclink_v340.dis"

echo "[2/3] Ghidra decompile -> re/sclink_v340.c"
proj=$(mktemp -d)
trap 'rm -rf "$proj"' EXIT
"$headless" "$proj" sclink \
    -import "$img" -overwrite \
    -processor ARM:LE:32:Cortex -loader BinaryLoader -loader-baseAddr $base \
    -scriptPath "$here/ghidra" -preScript Setup.java -postScript Dump.java "$re/sclink_v340.c" \
    > "$proj/headless.log" 2>&1 || { tail -20 "$proj/headless.log" >&2; exit 1; }

echo "[3/3] resolve literal pools -> re/sclink_v340_r.c"
python3 -I "$here/resolve_dat.py" "$img" "$re/sclink_v340.c" "$re/sclink_v340_r.c"

echo "done. tools/fn.sh <addr> prints a function from re/sclink_v340_r.c"
