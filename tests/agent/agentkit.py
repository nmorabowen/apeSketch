"""Helpers for the agent tests: a live in-process host with its ``host.json`` stamp."""

from __future__ import annotations

import base64
import io
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from apeSketch.agent import bodies
from apeSketch.agent.bodies import Backend
from apeSketch.document import Document
from apeSketch.host.instance import HostStamp, clear_stamp, write_stamp
from livehost import LiveHost


def stamp(host: LiveHost) -> None:
    """Write the stamp ``python -m apeSketch`` writes: this process is the host."""
    write_stamp(
        host.paths.stamp,
        HostStamp(
            pid=os.getpid(),
            http_port=host.http_port,
            ws_port=host.ws_port,
            root=str(host.paths.root),
            advertise_host="127.0.0.1",
            agent_token=host.auth.agent_token,
        ),
    )


@contextmanager
def stamped_host(root: Path, *, document: Document | None = None) -> Iterator[LiveHost]:
    """A live host on ``root`` that agents find through ``host.json``."""
    with LiveHost(root, document=document, ws=False) as host:
        stamp(host)
        try:
            yield host
        finally:
            clear_stamp(host.paths.stamp)


def ok(backend: Backend, name: str, **arguments: Any) -> dict[str, Any]:
    """Call a tool and require ``ok``; the envelope."""
    envelope = bodies.call(backend, name, arguments)
    assert envelope["ok"] is True, envelope
    return envelope


def refused(backend: Backend, name: str, code: str, **arguments: Any) -> dict[str, Any]:
    """Call a tool and require the failure ``code``; the envelope's ``error``."""
    envelope = bodies.call(backend, name, arguments)
    assert envelope["ok"] is False, envelope
    assert envelope["error"]["code"] == code, envelope
    return envelope["error"]


def text_op(content: str, x: float, y: float, width: float, height: float) -> dict[str, Any]:
    return {
        "op": "add_text",
        "text_id": "",
        "content": content,
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "font_size": 20,
    }


def stroke_op(points: list[tuple[float, float]], color: str = "#1f4e79") -> dict[str, Any]:
    return {
        "op": "add_stroke",
        "stroke_id": "",
        "points": [[x, y, 0.0, 0.5] for x, y in points],
        "style": {"color": color, "width": 3.0},
    }


def png_image(envelope: dict[str, Any]) -> Any:
    from PIL import Image

    return Image.open(io.BytesIO(base64.b64decode(envelope["png_base64"]))).convert("RGB")
