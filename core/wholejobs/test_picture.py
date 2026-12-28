"""The reader of the pictures reads what any QR reader reads; the pictures are made by ``segno``."""

from __future__ import annotations

import io
from itertools import product

import pytest
import segno

from .checks import JobFailed
from .picture import read

LINK = "tstdesk://pair?h=100.64.0.7&p=37483&c=MXB4KGNZ&n=desk"


def _lines(code: segno.QRCode, **more: object) -> str:
    """Drawn with lines, a row at a time."""
    out = io.BytesIO()
    code.save(out, kind="svg", xmldecl=False, svgns=True, **more)
    return out.getvalue().decode()


def in_squares(code: segno.QRCode) -> str:
    """Drawn in another way: a square for each dark place, on a ground given in per cent."""
    dark = [(x, y) for y, row in enumerate(code.matrix) for x, so in enumerate(row) if so]
    path = "".join(f"M{x + 4},{y + 4}h1v1h-1z" for x, y in dark)
    size = len(code.matrix) + 8
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size * 5}px" height="{size * 5}px">'
        '<rect width="100%" height="100%" fill="#FFFFFF"/>'
        f'<g transform="scale(5)"><path d="{path}" fill="#102030"/></g></svg>'
    )


@pytest.mark.parametrize(("version", "error"), [*product((1, 4, 7, 10, 14, 20), "lmqh")])
def test_a_code_of_every_kind_is_read(version: int, error: str) -> None:
    for text in ("a:/?&", "AB-12", "0123456"):
        code = segno.make(text, version=version, error=error, boost_error=False)
        assert read(_lines(code, border=2)) == text


@pytest.mark.parametrize("text", [LINK, LINK * 6])
def test_it_does_not_matter_how_it_isin_squares(text: str) -> None:
    code = segno.make(text)
    assert read(_lines(code, border=0)) == text
    assert read(_lines(code, border=4, scale=3, dark="black", light="white")) == text
    assert read(in_squares(code)) == text


def test_a_picture_that_no_phone_could_read_is_told() -> None:
    whole = in_squares(segno.make(LINK))
    with pytest.raises(JobFailed, match=r"damaged|how it is made|no QR code"):
        read(whole.replace("M20,", "M21,"))
    with pytest.raises(JobFailed, match="empty"):
        read(whole.replace("#102030", "#FFFFFF"))
