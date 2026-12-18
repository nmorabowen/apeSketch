"""QR SVG pairing helper tests."""

from __future__ import annotations

import pytest

from apeSketch.errors import DocumentError
from apeSketch.host.qr_svg import board_qr_svg


def test_board_qr_svg_contains_svg_root() -> None:
    try:
        svg = board_qr_svg("http://192.168.1.10:9968/")
    except DocumentError:
        pytest.skip("segno not installed")
    assert "<svg" in svg
    # QR payload is rendered as modules; the plaintext URL need not appear.
    assert len(svg) > 100


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.10:9968/",
        "http://192.168.100.250:49152/?room=abcdef0123456789&token=" + "x" * 64,
    ],
)
def test_board_qr_svg_scales_instead_of_cropping(url: str) -> None:
    """The pair page resizes the SVG; without a viewBox the browser clips it."""
    try:
        svg = board_qr_svg(url)
    except DocumentError:
        pytest.skip("segno not installed")
    root = svg[: svg.index(">")]
    assert "viewBox=" in root
    assert "width=" not in root
    assert "height=" not in root
