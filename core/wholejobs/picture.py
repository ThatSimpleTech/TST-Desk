"""What a phone's camera reads in the picture of a pairing code.

``read(svg)`` paints the picture and reads the QR code in it, as any phone does, so it does not
matter how an engine draws it: with lines, with squares, large or small. It is no camera: the
picture has to be straight and whole. A code that is not sound says so.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from itertools import pairwise
from xml.etree import ElementTree

from .checks import JobFailed

#: The picture is painted this many dots wide.
_DOTS = 1200
#: For each level of repair (as its two bits say it) and each version from 1 to 20: the bytes for
#: repair in a block, and the number of blocks. From the standard, ISO/IEC 18004.
_REPAIR = {
    1: (7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28),
    0: (10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26),
    3: (13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30),
    2: (17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28),
}
_BLOCKS = {
    1: (1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8),
    0: (1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16),
    3: (1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20),
    2: (1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25),
}
_MASKS = (
    lambda x, y: (x + y) % 2,
    lambda x, y: y % 2,
    lambda x, y: x % 3,
    lambda x, y: (x + y) % 3,
    lambda x, y: (x // 3 + y // 2) % 2,
    lambda x, y: x * y % 2 + x * y % 3,
    lambda x, y: (x * y % 2 + x * y % 3) % 2,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2,
)
_LETTERS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"

Point = tuple[float, float]
Squares = list[list[bool]]


def read(svg: str) -> str:
    """The text in the QR code of this picture."""
    return _text(_codewords(_squares(_paint(svg))))


# -- the picture -----------------------------------------------------------------------


def _paint(svg: str) -> list[bytearray]:
    """The picture as rows of dots, 1 where it is dark; later shapes lie over earlier ones."""
    top = ElementTree.fromstring(svg)
    box = [float(n) for n in re.findall(r"[-\d.]+", top.get("viewBox", ""))]
    if len(box) != 4:
        box = [0, 0, *(float(re.sub(r"[^\d.]", "", top.get(n, "")) or 0) for n in _SIZE)]
    if not box[2] or not box[3]:
        raise JobFailed("the picture of the code does not say how large it is")
    scale = _DOTS / box[2]
    rows = [bytearray(_DOTS) for _ in range(round(box[3] * scale))]
    for shape, (wide, high, right, down) in _placed(top, (1.0, 1.0, 0.0, 0.0)):
        for corners, colour in _shapes(shape, box):
            dark = _dark(colour)
            if dark is not None:
                moved = [
                    ((x * wide + right - box[0]) * scale, (y * high + down - box[1]) * scale)
                    for x, y in corners
                ]
                _fill(rows, moved, dark)
    return rows


_SIZE = ("width", "height")
#: How a shape is drawn larger (across, down) and moved (right, down).
Place = tuple[float, float, float, float]


def _placed(shape: ElementTree.Element, at: Place) -> Iterator[tuple[ElementTree.Element, Place]]:
    """The element and all in it, in the order in which they are painted, each with its place."""
    wide, high, right, down = at
    for how, what in re.findall(r"(\w+)\(([^)]*)\)", shape.get("transform", "")):
        numbers = [float(n) for n in re.findall(r"[-\d.]+", what)]
        if how == "scale":
            wide, high = wide * numbers[0], high * numbers[-1]
        elif how == "translate":
            right, down = right + numbers[0] * wide, down + (numbers[1:] or [0])[0] * high
        else:
            raise JobFailed(f"the picture of the code is changed by {how}, which is not read here")
    yield shape, (wide, high, right, down)
    for inner in shape:
        yield from _placed(inner, (wide, high, right, down))


def _shapes(shape: ElementTree.Element, box: Sequence[float]) -> Iterator[tuple[list[Point], str]]:
    """The areas an element covers, each with its colour."""
    kind = shape.tag.rpartition("}")[2]
    if kind == "rect":
        x, y, width, height = (
            float(n[:-1]) / 100 * whole if n.endswith("%") else float(n)
            for n, whole in ((shape.get(name, "0"), box[2 + i % 2])
                             for i, name in enumerate(("x", "y", *_SIZE)))
        )  # fmt: skip
        corners = [(x, y), (x + width, y), (x + width, y + height), (x, y + height)]
        yield corners, shape.get("fill", "#000")
    elif kind == "path":
        stroke, half = shape.get("stroke"), float(shape.get("stroke-width", "1")) / 2
        for line in _lines(shape.get("d", "")):
            if stroke is None:
                yield line, shape.get("fill", "#000")
                continue
            for (x, y), (x_end, y_end) in pairwise(line):
                wide, high = (0.0, half) if y == y_end else (half, 0.0)
                left, right = sorted((x, x_end))
                upper, lower = sorted((y, y_end))
                yield (
                    [(left - wide, upper - high), (right + wide, upper - high),
                     (right + wide, lower + high), (left - wide, lower + high)],
                    stroke,
                )  # fmt: skip


def _lines(path: str) -> Iterator[list[Point]]:
    """The lines of a path, each from one move of the pen to the next."""
    x = y = 0.0
    line: list[Point] = []
    for verb, rest in re.findall(r"([a-zA-Z])([^a-zA-Z]*)", path):
        numbers = [float(n) for n in re.findall(r"-?(?:\d+\.?\d*|\.\d+)", rest)]
        here = verb.islower()
        kind = verb.upper()
        if kind == "Z":
            x, y = line[0]
            line.append((x, y))
            continue
        if kind not in "MLHV":
            raise JobFailed(f"the picture of the code has a {verb!r} in a path: no straight line")
        step = 1 if kind in "HV" else 2
        for i in range(0, len(numbers), step):
            if kind == "H":
                x = numbers[i] + x * here
            elif kind == "V":
                y = numbers[i] + y * here
            else:
                x, y = numbers[i] + x * here, numbers[i + 1] + y * here
            if kind == "M" and i == 0:
                if len(line) > 1:
                    yield line
                line = []
            line.append((x, y))
    if len(line) > 1:
        yield line


def _dark(colour: str) -> bool | None:
    """Whether a colour is a dark one; None for no colour at all."""
    named = {"black": "#000", "white": "#fff"}.get(colour.lower(), colour)
    if named == "none":
        return None
    digits = named.removeprefix("#")
    if len(digits) == 3:
        digits = "".join(digit * 2 for digit in digits)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", digits):
        raise JobFailed(f"the picture of the code has the colour {colour!r}")
    return sum(bytes.fromhex(digits)) < 3 * 128


def _fill(rows: list[bytearray], corners: Sequence[Point], dark: bool) -> None:
    """Paint the area inside these corners, row by row."""
    edges = [(a, b) for a, b in zip(corners, [*corners[1:], corners[0]], strict=True)
             if a[1] != b[1]]  # fmt: skip
    if not edges:
        return
    first = max(0, round(min(y for _, y in corners)))
    last = min(len(rows), round(max(y for _, y in corners)))
    for number in range(first, last):
        middle = number + 0.5
        cuts = sorted(
            a[0] + (middle - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            for a, b in edges
            if min(a[1], b[1]) <= middle < max(a[1], b[1])
        )
        for left, right in zip(cuts[::2], cuts[1::2], strict=True):
            start, end = max(0, round(left)), min(_DOTS, round(right))
            rows[number][start:end] = bytes([dark]) * max(0, end - start)


def _squares(rows: Sequence[bytearray]) -> Squares:
    """The code's own small squares, dark or light, from the dots of the picture."""
    inked = [n for n, row in enumerate(rows) if 1 in row]
    if not inked:
        raise JobFailed("the picture of the code is empty")
    top, bottom = inked[0], inked[-1] + 1
    left = min(rows[n].index(1) for n in inked)
    right = max(rows[n].rindex(1) for n in inked) + 1
    # The corner is a square seven wide, and light beside it.
    middle = top + 1
    seven = rows[middle].index(0, left) - left
    about = (right - left) / (seven / 7)
    size = 4 * round((about - 17) / 4) + 17  # there are no others, and a dot is a dot
    if size < 21 or abs((right - left) - (bottom - top)) > 2:
        raise JobFailed(f"the picture of the code is no QR code: some {about:.0f} squares wide")
    one = (right - left) / size
    return [
        [bool(rows[int(top + (y + 0.5) * one)][int(left + (x + 0.5) * one)]) for x in range(size)]
        for y in range(size)
    ]


# -- the code --------------------------------------------------------------------------


def _codewords(squares: Squares) -> tuple[int, list[int]]:
    """The version of the code and its bytes of data, in their order."""
    size = len(squares)
    version = (size - 17) // 4
    level, mask = _format(squares)
    if version > 20:
        raise JobFailed(f"the picture's code has version {version}; up to 20 are read here")
    own = _own_places(version)
    bits: list[int] = []
    up = True
    for right in (*range(size - 1, 6, -2), *range(5, 0, -2)):
        for y in range(size - 1, -1, -1) if up else range(size):
            for x in (right, right - 1):
                if (x, y) not in own:
                    bits.append(int(squares[y][x] != (_MASKS[mask](x, y) == 0)))
        up = not up
    whole = [int("".join(map(str, bits[i : i + 8])), 2) for i in range(0, len(bits) - 7, 8)]
    blocks, repair = _BLOCKS[level][version - 1], _REPAIR[level][version - 1]
    short = len(whole) // blocks - repair
    longer = len(whole) % blocks
    lengths = [short + (n >= blocks - longer) for n in range(blocks)]
    data: list[list[int]] = [[] for _ in range(blocks)]
    stream = iter(whole)
    for i in range(max(lengths)):
        for n in range(blocks):
            if i < lengths[n]:
                data[n].append(next(stream))
    rest = [[*block] for block in data]
    for _ in range(repair):
        for n in range(blocks):
            rest[n].append(next(stream))
    if not all(_sound(block, repair) for block in rest):
        raise JobFailed("the picture's code is damaged: its bytes for repair do not fit")
    return version, [byte for block in data for byte in block]


def _format(squares: Squares) -> tuple[int, int]:
    """The level of repair and the mask, from beside the first corner."""
    places = [(8, y) for y in (0, 1, 2, 3, 4, 5, 7, 8)] + [(x, 8) for x in (7, 5, 4, 3, 2, 1, 0)]
    found = sum(squares[y][x] << i for i, (x, y) in enumerate(places)) ^ 0x5412
    kind = found >> 10
    check = kind
    for _ in range(10):
        check = (check << 1) ^ ((check >> 9) * 0x537)
    if found != kind << 10 | check:
        raise JobFailed("the picture's code does not say how it is made")
    return kind >> 3, kind & 7


def _own_places(version: int) -> set[Point]:
    """The squares that carry no data: corners, marks and what the code says of itself."""
    size = version * 4 + 17
    found: set[Point] = {(6, n) for n in range(size)} | {(n, 6) for n in range(size)}
    for left, top in ((0, 0), (size - 8, 0), (0, size - 8)):
        found |= {(left + x, top + y) for x in range(8) for y in range(8)}
    found |= {(8, n) for n in (*range(9), *range(size - 8, size))}
    found |= {(n, 8) for n in (*range(9), *range(size - 8, size))}
    if version >= 7:
        far = [(size - 11 + a, b) for a in range(3) for b in range(6)]
        found |= {*far, *((b, a) for a, b in far)}
    if version > 1:
        count = version // 7 + 2
        step = (version * 8 + count * 3 + 5) // (count * 4 - 4) * 2
        lines = [6, *(size - 7 - n * step for n in range(count - 1))]
        corners = {(6, 6), (6, size - 7), (size - 7, 6)}
        for x, y in {(a, b) for a in lines for b in lines} - corners:
            found |= {(x + a, y + b) for a in range(-2, 3) for b in range(-2, 3)}
    return found


def _sound(block: Sequence[int], repair: int) -> bool:
    """Whether a block and its bytes for repair belong together."""
    for n in range(repair):
        value = 0
        for byte in block:
            for _ in range(n):  # times two, n times, in the field the code is made in
                value = (value << 1) ^ ((value >> 7) * 0x11D)
            value ^= byte
        if value:
            return False
    return True


def _text(code: tuple[int, list[int]]) -> str:
    """What the bytes say: letters, digits or bytes, each part in its own way."""
    version, data = code
    bits = "".join(f"{byte:08b}" for byte in data)
    at = 0

    def take(count: int) -> int:
        nonlocal at
        at += count
        return int(bits[at - count : at], 2)

    wide = version >= 10
    said = b""
    while len(bits) - at >= 4 and (kind := take(4)):
        if kind == 4:
            said += bytes(take(8) for _ in range(take(16 if wide else 8)))
        elif kind == 2:
            count = take(11 if wide else 9)
            for _ in range(count // 2):
                first, second = divmod(take(11), 45)
                said += (_LETTERS[first] + _LETTERS[second]).encode()
            said += _LETTERS[take(6)].encode() if count % 2 else b""
        elif kind == 1:
            count = take(12 if wide else 10)
            for part in [3] * (count // 3) + ([count % 3] if count % 3 else []):
                said += f"{take((0, 4, 7, 10)[part]):0{part}d}".encode()
        elif kind == 7:
            take(8)  # which alphabet the bytes are in: always UTF-8 here
        else:
            raise JobFailed(f"the picture's code has a part of the kind {kind}")
    return said.decode("utf-8", "replace")
