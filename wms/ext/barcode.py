"""Barcode encoding and validation without external services.

Code 128 (auto B/C), EAN-13, UPC-A and QR (via segno) for SVG output; thermal printer languages
use their native barcode commands, so these encoders are only needed for browser / PDF printing
and for validating codes before anything is printed.
"""
from __future__ import annotations

import re

import segno

# Code 128 bar/space widths for symbol values 0..106 (106 = stop, 13 modules).
_C128 = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 "
    "113222 123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 "
    "212123 212321 232121 111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 "
    "113123 113321 133121 313121 211331 231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 "
    "314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 "
    "241211 221114 413111 241112 134111 111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 "
    "214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 114131 311141 411131 211412 211214 "
    "211232 2331112"
).split()
assert len(_C128) == 107 and all(sum(map(int, p)) == 11 for p in _C128[:106]) and sum(map(int, _C128[106])) == 13
START_B, START_C, CODE_B, CODE_C, STOP = 104, 105, 100, 99, 106


def code128_values(data: str) -> list[int]:
    """Symbol values incl. start, checksum and stop; digit runs of 4+ use subset C."""
    if not data or any(ord(c) < 32 or ord(c) > 126 for c in data):
        raise ValueError("Code 128 data must be printable ASCII")
    values: list[int] = []
    i, subset = 0, None
    while i < len(data):
        run = len(re.match(r"\d*", data[i:]).group(0))
        use_c = run >= 4 and (subset == "C" or run >= 6 or i == 0 or i + run == len(data))
        if use_c:
            run -= run % 2
            if subset != "C":
                values.append(START_C if subset is None else CODE_C)
                subset = "C"
            for k in range(i, i + run, 2):
                values.append(int(data[k:k + 2]))
            i += run
        else:
            if subset != "B":
                values.append(START_B if subset is None else CODE_B)
                subset = "B"
            values.append(ord(data[i]) - 32)
            i += 1
    checksum = (values[0] + sum(v * n for n, v in enumerate(values[1:], 1))) % 103
    return values + [checksum, STOP]


def code128_modules(data: str) -> str:
    """'1' = bar module, '0' = space module."""
    out = []
    for value in code128_values(data):
        for k, w in enumerate(_C128[value]):
            out.append(("1" if k % 2 == 0 else "0") * int(w))
    return "".join(out)


_L = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"]
_R = ["".join("1" if b == "0" else "0" for b in x) for x in _L]
_G = [x[::-1] for x in _R]
_PARITY = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"]


def gtin_check_digit(body: str) -> int:
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10


def valid_gtin(code: str, lengths=(8, 12, 13, 14)) -> bool:
    return bool(re.fullmatch(r"\d+", code or "")) and len(code) in lengths and gtin_check_digit(code[:-1]) == int(code[-1])


def ean13_modules(code: str) -> str:
    if len(code) == 12:
        code = "0" + code  # UPC-A is EAN-13 with a leading zero
    if not valid_gtin(code, (13,)):
        raise ValueError(f"{code} is not a valid EAN-13 / UPC-A (check digit)")
    first, left, right = int(code[0]), code[1:7], code[7:]
    bits = "101" + "".join((_L if p == "L" else _G)[int(d)] for p, d in zip(_PARITY[first], left))
    return bits + "01010" + "".join(_R[int(d)] for d in right) + "101"


FNSKU_RE = re.compile(r"^(X0|B0)[0-9A-Z]{8}$")


def validate_code(kind: str, code: str) -> str:
    """Normalise and check a code before it is printed; raises ValueError with a readable reason."""
    code = (code or "").strip().upper() if kind == "fnsku" else (code or "").strip()
    if not code:
        raise ValueError("No code to print")
    if kind == "fnsku" and not FNSKU_RE.match(code):
        raise ValueError(f"{code} is not an Amazon FNSKU (10 characters starting with X0, or an ASIN B0…)")
    if kind == "ean13" and not valid_gtin(code, (13,)):
        raise ValueError(f"{code} is not a valid EAN-13 (13 digits, check digit {gtin_check_digit(code[:12]) if len(code) >= 12 and code[:12].isdigit() else '?'})")
    if kind == "upca" and not valid_gtin(code, (12,)):
        raise ValueError(f"{code} is not a valid UPC-A (12 digits with check digit)")
    if kind == "gtin" and not valid_gtin(code, (12, 13, 14)):
        raise ValueError(f"{code} is not a valid GTIN-12/13/14")
    if kind == "code128":
        code128_values(code)
    return code


def _bars_svg(bits: str, x: float, y: float, module: float, height: float) -> str:
    rects, i = [], 0
    while i < len(bits):
        if bits[i] == "1":
            j = i
            while j < len(bits) and bits[j] == "1":
                j += 1
            rects.append(f'<rect x="{x + i * module:.3f}" y="{y:.3f}" width="{(j - i) * module:.3f}" height="{height:.3f}"/>')
            i = j
        else:
            i += 1
    return "".join(rects)


def barcode_svg(kind: str, data: str, x: float, y: float, width: float, height: float) -> str:
    """Bars scaled to fit ``width`` (mm) with quiet zones; coordinates are in mm."""
    bits = ean13_modules(data) if kind in ("ean13", "upca") else code128_modules(data)
    quiet = 9 if kind in ("ean13", "upca") else 10
    module = width / (len(bits) + 2 * quiet)
    return _bars_svg(bits, x + quiet * module, y, module, height)


def qr_svg(data: str, x: float, y: float, size: float) -> str:
    qr = segno.make(data, error="m", micro=False)
    matrix = list(qr.matrix_iter(border=0))
    cell = size / len(matrix)
    parts = []
    for r, row in enumerate(matrix):
        c = 0
        while c < len(row):
            if row[c]:
                d = c
                while d < len(row) and row[d]:
                    d += 1
                parts.append(f'<rect x="{x + c * cell:.3f}" y="{y + r * cell:.3f}" width="{(d - c) * cell:.3f}" height="{cell:.3f}"/>')
                c = d
            else:
                c += 1
    return "".join(parts)


def qr_modules(data: str) -> int:
    return segno.make(data, error="m", micro=False).symbol_size(border=0)[0]
