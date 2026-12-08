"""Guess the flash load address of a raw Cortex-M image by scoring pointer targets."""
import struct, sys

d = open(sys.argv[1], 'rb').read()
words = [struct.unpack_from('<I', d, o)[0] for o in range(0, len(d) - 3, 4)]
for base in range(0x08000000, 0x08010001, 0x400):
    score = 0
    for w in words:
        if w & 1 and base <= w < base + len(d):
            off = (w & ~1) - base
            # Thumb PUSH {..., lr} at target = likely function start
            if off + 1 < len(d) and d[off + 1] == 0xB5:
                score += 1
    print(hex(base), score)
