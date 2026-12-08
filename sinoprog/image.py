"""Load a firmware image from a .bin (raw) or .hex (Intel HEX) file."""
from __future__ import annotations

from pathlib import Path


def load_image(path: str) -> tuple[int, bytes]:
    """Return (base_address, bytes). For .bin the base is 0. For .hex the base is the lowest address in
    the file and gaps are filled with 0xFF."""
    p = Path(path)
    if p.suffix.lower() == ".hex":
        return _load_ihex(p.read_text())
    return 0, p.read_bytes()


def _load_ihex(text: str) -> tuple[int, bytes]:
    chunks: dict[int, int] = {}
    upper = 0
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if not line.startswith(":"):
            raise ValueError(f"Intel HEX line {lineno}: no ':' start code")
        b = bytes.fromhex(line[1:])
        count, addr_hi, addr_lo, rtype = b[0], b[1], b[2], b[3]
        payload = b[4:4 + count]
        if len(payload) != count or (sum(b) & 0xFF) != 0:
            raise ValueError(f"Intel HEX line {lineno}: bad length or checksum")
        if rtype == 0x00:          # data
            base = (upper << 16) + (addr_hi << 8) + addr_lo
            for i, byte in enumerate(payload):
                chunks[base + i] = byte
        elif rtype == 0x01:        # EOF
            break
        elif rtype == 0x04:        # extended linear address
            upper = (payload[0] << 8) + payload[1]
        elif rtype == 0x02:        # extended segment address
            upper = ((payload[0] << 8) + payload[1]) >> 12
        # other record types (03/05 start address) carry no flash data; ignore
    if not chunks:
        raise ValueError("Intel HEX: no data records")
    lo, hi = min(chunks), max(chunks)
    out = bytearray(b"\xff" * (hi - lo + 1))
    for a, v in chunks.items():
        out[a - lo] = v
    return lo, bytes(out)
