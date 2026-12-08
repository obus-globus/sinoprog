"""Annotate Ghidra C output: replace DAT_<flash addr> with the literal word stored there."""
import re, struct, sys

BASE = 0x08005000
img = open(sys.argv[1], 'rb').read()
src = open(sys.argv[2]).read()

def sub(m):
    a = int(m.group(2), 16)
    off = a - BASE
    if 0 <= off <= len(img) - 4:
        return '0x%08x' % struct.unpack_from('<I', img, off)[0]
    return m.group(0)

open(sys.argv[3], 'w').write(re.sub(r'\b(_?DAT|PTR_DAT)_(08[0-9a-f]{6})\b', sub, src))
