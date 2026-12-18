"""QR helpers for LAN pairing (optional segno dependency)."""

from __future__ import annotations

from apeSketch.errors import DocumentError


def board_qr_svg(url: str, *, scale: int = 8, border: int = 2) -> str:
    """Return an SVG document for the board join URL.

    The SVG carries a ``viewBox`` and no fixed ``width``/``height``, so the
    pair page can size it to any box and it scales instead of being clipped.
    A long LAN URL makes a larger QR version, which a fixed size would crop.
    """
    try:
        import segno
    except ImportError as exc:
        raise DocumentError(
            "QR pairing requires segno. Install with: pip install apeSketch"
        ) from exc
    qr = segno.make(url, error="m")
    return qr.svg_inline(
        scale=scale,
        border=border,
        dark="#101820",
        light="#f4f0e6",
        omitsize=True,
    )
