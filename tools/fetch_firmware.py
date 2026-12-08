#!/usr/bin/env python3
"""Download the SC LINK dongle firmware images this project was reverse-engineered from.

The firmware is SinOne's, so it isn't committed here; this fetches it on demand into re/. The two
images are pinned to the exact versions the emulator cross-check (tools/emu.py) and the notes were
written against. A different version would shift the function addresses. Byte hashes are verified
after extraction.

    uv run python tools/fetch_firmware.py          # fetch any missing images
    uv run python tools/fetch_firmware.py --force   # re-fetch even if present

Needs only the Python standard library and a working connection to socmcu.com.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import sys
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

RE_DIR = Path(__file__).resolve().parent.parent / "re"

# One entry per image: the vendor zip, the .iap member inside it, where it lands, and its sha256.
IMAGES = [
    {
        "out": "sclink_v340.bin",
        "url": "https://www.socmcu.com/upfile/HW_SCLINK_V3.40 2026.03.20.zip",
        "member_suffix": ".iap",
        "sha256": "dc73bdc736f02dd96dfc5a9b80b0a4b76700f6141ccd70197cf3cfb33d3666d0",
    },
    {
        "out": "sclinkpro_v145.bin",
        "url": "https://www.socmcu.com/upfile/HW_SCLINKPRO_V1.45 2026.03.20.zip",
        "member_suffix": ".iap",
        "sha256": "5d080a2ddf00c2329a5217ba288c2f566c0bff44a441984698b1f420cbd25021",
    },
]


def fetch(url: str) -> bytes:
    # socmcu.com's path has spaces and the server is picky about a user agent.
    safe = urllib.parse.quote(url, safe=":/")
    req = urllib.request.Request(safe, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 (fixed vendor host)
        return r.read()


def extract_iap(zip_bytes: bytes, suffix: str) -> bytes:
    zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    names = [n for n in zf.namelist() if n.lower().endswith(suffix)]
    if len(names) != 1:
        raise SystemExit(f"expected one *{suffix} in the zip, found {names}")
    return zf.read(names[0])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true", help="re-download even if the file already exists")
    args = ap.parse_args(argv)

    RE_DIR.mkdir(exist_ok=True)
    for img in IMAGES:
        dest = RE_DIR / img["out"]
        if dest.exists() and not args.force:
            got = hashlib.sha256(dest.read_bytes()).hexdigest()
            state = "ok" if got == img["sha256"] else "PRESENT BUT HASH MISMATCH"
            print(f"{dest.name}: already here ({state})")
            continue
        print(f"{dest.name}: downloading {img['url']}")
        data = extract_iap(fetch(img["url"]), img["member_suffix"])
        got = hashlib.sha256(data).hexdigest()
        if got != img["sha256"]:
            raise SystemExit(
                f"{dest.name}: sha256 mismatch\n  got      {got}\n  expected {img['sha256']}\n"
                "The vendor may have re-published a different build under this name; the RE notes and "
                "emu.py are pinned to the expected one."
            )
        dest.write_bytes(data)
        print(f"{dest.name}: wrote {len(data)} bytes, sha256 ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
