#!/bin/sh
# Print decompiled functions by address from re/sclink_v340_r.c, dropping blank lines and local declarations.
for f in "$@"; do
  awk -v f="// ==== FUN_$f @" 'index($0,f)==1{p=1;print;next} p&&/^\/\/ ==== /{exit} p' "$(dirname "$0")/../re/sclink_v340_r.c" \
   | grep -v '^$' | grep -vE '^\s+(undefined[0-9]?|int|uint|char|byte|short|ushort|bool|code|longlong|ulonglong) \*?[a-zA-Z_]+[0-9_]*( \[[0-9]+\])?;'
done
