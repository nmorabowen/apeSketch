"""Object types for the Document: ink, images, text, and the page that holds them.

Every object on a page shares one envelope (ADR 0016, spec 0.1):

``id``
    Stable id, unique on its page across every kind. Kept as the legacy
    ``<kind>_id`` field too (``stroke_id``, ``image_id``, ``text_id``), which
    the ops and ``board.js`` use.
``kind``
    ``"stroke"``, ``"image"`` or ``"text"`` (later phases add more).
``author``, ``layer``, ``locked``
    As before; strokes gain ``locked``.
``z``
    Integer stacking key. It increases strictly along ``Page.z_order``
    (bottom first); a new object gets the top of the stack; transforms keep it.
``group_id``
    Always ``None`` until groups land (spec item 10).
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from typing import ClassVar, Literal, TypeVar

from apeSketch.assets import is_asset_id
from apeSketch.errors import DocumentError

ObjectKind = Literal["stroke", "image", "text"]
OBJECT_KINDS: tuple[ObjectKind, ...] = ("stroke", "image", "text")


def _envelope_dict(obj_id: str, kind: str, *, z: int, group_id: str | None) -> dict[str, object]:
    return {"id": obj_id, "kind": kind, "z": z, "group_id": group_id}


def _parse_envelope(
    data: dict[str, object], *, kind: str, legacy_key: str
) -> tuple[str, int, str | None]:
    """Read ``id`` / ``<kind>_id``, ``kind``, ``z`` and ``group_id`` from an object dict."""
    legacy = data.get(legacy_key)
    new_id = data.get("id")
    obj_id = legacy if legacy is not None else new_id
    if not isinstance(obj_id, str) or obj_id == "":
        raise ValueError(f"{legacy_key} must be a non-empty string")
    if new_id is not None and new_id != obj_id:
        raise ValueError(f"id {new_id!r} does not match {legacy_key} {obj_id!r}")
    raw_kind = data.get("kind", kind)
    if raw_kind != kind:
        raise ValueError(f"object {obj_id!r} has kind {raw_kind!r}, expected {kind!r}")
    z = data.get("z", 0)
    if not isinstance(z, int) or isinstance(z, bool):
        raise ValueError(f"object {obj_id!r}: z must be an int")
    group_id = data.get("group_id")
    if group_id is not None and (not isinstance(group_id, str) or group_id == ""):
        raise ValueError(f"object {obj_id!r}: group_id must be null or a non-empty string")
    return obj_id, z, group_id



@dataclass(frozen=True, slots=True)
class InkPoint:
    """One sample in page space (prototype units: CSS pixels, top-left origin)."""

    x: float
    y: float
    t: float
    pressure: float = 0.5

    def to_list(self) -> list[float]:
        return [self.x, self.y, self.t, self.pressure]

    @classmethod
    def from_list(cls, values: list[float] | tuple[float, ...]) -> InkPoint:
        if len(values) < 3:
            raise ValueError("point needs at least x, y, t")
        pressure = float(values[3]) if len(values) > 3 else 0.5
        return cls(x=float(values[0]), y=float(values[1]), t=float(values[2]), pressure=pressure)


@dataclass(frozen=True, slots=True)
class StrokeStyle:
    color: str = "#111111"
    width: float = 2.0
    kind: str = "pen"  # pen | fountain | chalk
    tip: str = "round"  # round | square | chisel

    def to_dict(self) -> dict[str, object]:
        return {
            "color": self.color,
            "width": self.width,
            "kind": self.kind,
            "tip": self.tip,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> StrokeStyle:
        color = data.get("color", "#111111")
        width = data.get("width", 2.0)
        kind = data.get("kind", "pen")
        tip = data.get("tip", "round")
        if not isinstance(color, str):
            raise ValueError("style.color must be a string")
        if not isinstance(width, (int, float)):
            raise ValueError("style.width must be a number")
        if not isinstance(kind, str) or kind not in {"pen", "fountain", "chalk"}:
            raise ValueError("style.kind must be pen, fountain, or chalk")
        if not isinstance(tip, str) or tip not in {"round", "square", "chisel"}:
            raise ValueError("style.tip must be round, square, or chisel")
        return cls(color=color, width=float(width), kind=kind, tip=tip)


@dataclass(slots=True)
class Stroke:
    KIND: ClassVar[ObjectKind] = "stroke"

    stroke_id: str
    points: list[InkPoint] = field(default_factory=list)
    style: StrokeStyle = field(default_factory=StrokeStyle)
    layer: str = "default"
    author: str = ""
    open: bool = True
    locked: bool = False
    z: int = 0
    group_id: str | None = None

    @property
    def id(self) -> str:
        return self.stroke_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> Stroke:
        """An independent copy (points and style are immutable and shared)."""
        return replace(self, points=list(self.points))

    def to_dict(self) -> dict[str, object]:
        return {
            **_envelope_dict(self.stroke_id, self.KIND, z=self.z, group_id=self.group_id),
            "stroke_id": self.stroke_id,
            "points": [p.to_list() for p in self.points],
            "style": self.style.to_dict(),
            "layer": self.layer,
            "author": self.author,
            "open": self.open,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Stroke:
        stroke_id, z, group_id = _parse_envelope(data, kind=cls.KIND, legacy_key="stroke_id")
        raw_points = data.get("points", [])
        if not isinstance(raw_points, list):
            raise ValueError("points must be a list")
        points: list[InkPoint] = []
        for item in raw_points:
            if not isinstance(item, (list, tuple)):
                raise ValueError("each point must be a list")
            points.append(InkPoint.from_list([float(v) for v in item]))
        style_raw = data.get("style", {})
        if style_raw is None:
            style_raw = {}
        if not isinstance(style_raw, dict):
            raise ValueError("style must be an object")
        style = StrokeStyle.from_dict({str(k): v for k, v in style_raw.items()})
        layer = data.get("layer", "default")
        author = data.get("author", "")
        open_flag = data.get("open", False)
        locked = data.get("locked", False)
        if not isinstance(layer, str):
            raise ValueError("layer must be a string")
        if not isinstance(author, str):
            raise ValueError("author must be a string")
        if not isinstance(open_flag, bool):
            raise ValueError("open must be a bool")
        if not isinstance(locked, bool):
            raise ValueError("locked must be a bool")
        return cls(
            stroke_id=stroke_id,
            points=points,
            style=style,
            layer=layer,
            author=author,
            open=open_flag,
            locked=locked,
            z=z,
            group_id=group_id,
        )


@dataclass(slots=True)
class ImageObject:
    """Raster placed on the page (bytes live in AssetStore via asset_id)."""

    KIND: ClassVar[ObjectKind] = "image"

    image_id: str
    asset_id: str
    x: float
    y: float
    width: float
    height: float
    author: str = ""
    layer: str = "images"
    locked: bool = False
    z: int = 0
    group_id: str | None = None

    @property
    def id(self) -> str:
        return self.image_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> ImageObject:
        """An independent copy."""
        return replace(self)

    def to_dict(self) -> dict[str, object]:
        return {
            **_envelope_dict(self.image_id, self.KIND, z=self.z, group_id=self.group_id),
            "image_id": self.image_id,
            "asset_id": self.asset_id,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ImageObject:
        image_id, z, group_id = _parse_envelope(data, kind=cls.KIND, legacy_key="image_id")
        asset_id = data.get("asset_id")
        if not isinstance(asset_id, str) or asset_id == "":
            raise ValueError("asset_id must be a non-empty string")
        if not is_asset_id(asset_id):
            raise ValueError(f"asset_id {asset_id!r} is not a valid asset id")
        x = data.get("x", 0.0)
        y = data.get("y", 0.0)
        width = data.get("width", 1.0)
        height = data.get("height", 1.0)
        author = data.get("author", "")
        layer = data.get("layer", "images")
        locked = data.get("locked", False)
        if not all(isinstance(v, (int, float)) for v in (x, y, width, height)):
            raise ValueError("image x/y/width/height must be numbers")
        if float(width) <= 0 or float(height) <= 0:
            raise ValueError("image width/height must be positive")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("author/layer must be strings")
        if not isinstance(locked, bool):
            raise ValueError("locked must be a bool")
        return cls(
            image_id=image_id,
            asset_id=asset_id,
            x=float(x),
            y=float(y),
            width=float(width),
            height=float(height),
            author=author,
            layer=layer or "images",
            locked=locked,
            z=z,
            group_id=group_id,
        )


@dataclass(slots=True)
class TextRun:
    """Styled span inside a text block. Missing fields inherit box defaults."""

    text: str
    font_size: float | None = None
    bold: bool | None = None
    italic: bool | None = None
    color: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"text": self.text}
        if self.font_size is not None:
            payload["font_size"] = self.font_size
        if self.bold is not None:
            payload["bold"] = self.bold
        if self.italic is not None:
            payload["italic"] = self.italic
        if self.color is not None:
            payload["color"] = self.color
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> TextRun:
        text = data.get("text", "")
        if not isinstance(text, str):
            raise ValueError("run text must be a string")
        font_size = data.get("font_size")
        bold = data.get("bold")
        italic = data.get("italic")
        color = data.get("color")
        fs: float | None
        if font_size is None:
            fs = None
        elif isinstance(font_size, (int, float)) and float(font_size) > 0:
            fs = float(font_size)
        else:
            raise ValueError("run font_size must be a positive number")
        if bold is not None and not isinstance(bold, bool):
            raise ValueError("run bold must be a bool")
        if italic is not None and not isinstance(italic, bool):
            raise ValueError("run italic must be a bool")
        if color is not None and (not isinstance(color, str) or color == ""):
            raise ValueError("run color must be a non-empty string")
        return cls(
            text=text,
            font_size=fs,
            bold=bold if isinstance(bold, bool) else None,
            italic=italic if isinstance(italic, bool) else None,
            color=color if isinstance(color, str) else None,
        )


@dataclass(slots=True)
class TextBlock:
    """One paragraph or list item inside a text box."""

    kind: str = "p"  # p | ul | ol
    indent: int = 0
    runs: list[TextRun] = field(default_factory=list)

    def copy(self) -> TextBlock:
        """An independent copy, runs included."""
        return replace(self, runs=[replace(run) for run in self.runs])

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "indent": self.indent,
            "runs": [run.to_dict() for run in self.runs],
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> TextBlock:
        kind = data.get("kind", "p")
        indent = data.get("indent", 0)
        runs_raw = data.get("runs", [])
        if not isinstance(kind, str) or kind not in {"p", "ul", "ol"}:
            raise ValueError("block kind must be p, ul, or ol")
        if not isinstance(indent, int) or indent < 0 or indent > 6:
            raise ValueError("block indent must be an int 0..6")
        if not isinstance(runs_raw, list):
            raise ValueError("block runs must be a list")
        runs: list[TextRun] = []
        for item in runs_raw:
            if not isinstance(item, dict):
                raise ValueError("each run must be an object")
            runs.append(TextRun.from_dict({str(k): v for k, v in item.items()}))
        if not runs:
            runs = [TextRun(text="")]
        return cls(kind=kind, indent=indent, runs=runs)


def blocks_from_plain_content(content: str) -> list[TextBlock]:
    """Legacy plain content → one paragraph block per line."""
    lines = content.split("\n") if content else [""]
    return [TextBlock(kind="p", indent=0, runs=[TextRun(text=line)]) for line in lines]


def flatten_blocks(blocks: list[TextBlock]) -> str:
    lines: list[str] = []
    for block in blocks:
        lines.append("".join(run.text for run in block.runs))
    return "\n".join(lines)


def parse_blocks(raw: object | None, *, content: str = "") -> list[TextBlock]:
    if raw is None:
        return blocks_from_plain_content(content)
    if not isinstance(raw, list):
        raise ValueError("blocks must be a list")
    if not raw:
        return blocks_from_plain_content(content)
    blocks: list[TextBlock] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("each block must be an object")
        blocks.append(TextBlock.from_dict({str(k): v for k, v in item.items()}))
    return blocks


@dataclass(slots=True)
class TextObject:
    """Text box on the page: geometry is a window; typography lives in blocks."""

    KIND: ClassVar[ObjectKind] = "text"

    text_id: str
    content: str
    x: float
    y: float
    width: float
    height: float
    font_size: float = 28.0
    color: str = "#111111"
    bold: bool = False
    italic: bool = False
    author: str = ""
    layer: str = "text"
    locked: bool = False
    blocks: list[TextBlock] = field(default_factory=list)
    z: int = 0
    group_id: str | None = None

    def __post_init__(self) -> None:
        if not self.blocks:
            self.blocks = blocks_from_plain_content(self.content)

    @property
    def id(self) -> str:
        return self.text_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> TextObject:
        """An independent copy, blocks and runs included."""
        return replace(self, blocks=[block.copy() for block in self.blocks])

    def to_dict(self) -> dict[str, object]:
        return {
            **_envelope_dict(self.text_id, self.KIND, z=self.z, group_id=self.group_id),
            "text_id": self.text_id,
            "content": self.content,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "font_size": self.font_size,
            "color": self.color,
            "bold": self.bold,
            "italic": self.italic,
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
            "blocks": [block.to_dict() for block in self.blocks],
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> TextObject:
        text_id, z, group_id = _parse_envelope(data, kind=cls.KIND, legacy_key="text_id")
        content = data.get("content", "")
        if not isinstance(content, str):
            raise ValueError("content must be a string")
        x = data.get("x", 0.0)
        y = data.get("y", 0.0)
        width = data.get("width", 200.0)
        height = data.get("height", 40.0)
        font_size = data.get("font_size", 28.0)
        color = data.get("color", "#111111")
        bold = data.get("bold", False)
        italic = data.get("italic", False)
        author = data.get("author", "")
        layer = data.get("layer", "text")
        locked = data.get("locked", False)
        if not all(isinstance(v, (int, float)) for v in (x, y, width, height, font_size)):
            raise ValueError("text geometry must be numbers")
        if float(width) <= 0 or float(height) <= 0 or float(font_size) <= 0:
            raise ValueError("text width/height/font_size must be positive")
        if not isinstance(color, str) or color == "":
            raise ValueError("color must be a non-empty string")
        if not isinstance(bold, bool) or not isinstance(italic, bool):
            raise ValueError("bold/italic must be bools")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("author/layer must be strings")
        if not isinstance(locked, bool):
            raise ValueError("locked must be a bool")
        blocks = parse_blocks(data.get("blocks"), content=content)
        return cls(
            text_id=text_id,
            content=content if content else flatten_blocks(blocks),
            x=float(x),
            y=float(y),
            width=float(width),
            height=float(height),
            font_size=float(font_size),
            color=color,
            bold=bold,
            italic=italic,
            author=author,
            layer=layer or "text",
            locked=locked,
            blocks=blocks,
            z=z,
            group_id=group_id,
        )


PageObject = Stroke | ImageObject | TextObject
"""Any object a page holds. Every member carries the common envelope."""


def _float_field(data: dict[str, object], key: str, default: float) -> float:
    value = data.get(key, default)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"page {key} must be a number")
    return float(value)


def _object_dict(raw: object, what: str) -> dict[str, dict[str, object]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{what} must be an object")
    out: dict[str, dict[str, object]] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            raise ValueError(f"invalid {what} entry")
        out[key] = {str(k): v for k, v in value.items()}
    return out


def _id_list(raw: object, what: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{what} must be a list")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError(f"{what} entries must be strings")
        out.append(item)
    return out


@dataclass(slots=True)
class Page:
    """One page: per-kind object maps plus a single z-ordered id list.

    ``z_order`` is the draw order, bottom first, across every kind. It lists
    each object on the page exactly once; ids are unique across kinds.
    ``stroke_order`` / ``image_order`` / ``text_order`` are read-only views of
    it filtered by kind (schema v0 stored them; v1 does not).
    """

    page_id: str
    width: float = 1280.0
    height: float = 800.0
    background: str = "#f4f0e6"
    strokes: dict[str, Stroke] = field(default_factory=dict)
    images: dict[str, ImageObject] = field(default_factory=dict)
    texts: dict[str, TextObject] = field(default_factory=dict)
    z_order: list[str] = field(default_factory=list)

    # ---- queries

    @property
    def stroke_order(self) -> list[str]:
        return [oid for oid in self.z_order if oid in self.strokes]

    @property
    def image_order(self) -> list[str]:
        return [oid for oid in self.z_order if oid in self.images]

    @property
    def text_order(self) -> list[str]:
        return [oid for oid in self.z_order if oid in self.texts]

    def get(self, obj_id: str) -> PageObject | None:
        stroke = self.strokes.get(obj_id)
        if stroke is not None:
            return stroke
        image = self.images.get(obj_id)
        if image is not None:
            return image
        return self.texts.get(obj_id)

    def kind_of(self, obj_id: str) -> ObjectKind | None:
        obj = self.get(obj_id)
        return None if obj is None else obj.kind

    def objects(self) -> list[PageObject]:
        """Every object in draw order (bottom first)."""
        out: list[PageObject] = []
        for oid in self.z_order:
            obj = self.get(oid)
            if obj is not None:
                out.append(obj)
        return out

    def top_z(self) -> int | None:
        if not self.z_order:
            return None
        top = self.get(self.z_order[-1])
        return None if top is None else top.z

    def copy(self) -> Page:
        """An independent copy: changing it, or any object on it, leaves this page alone.

        ``Document.apply_batch`` applies a batch to such a copy and swaps it in
        only when every op succeeded. A new object kind must be copied here too.
        """
        return Page(
            page_id=self.page_id,
            width=self.width,
            height=self.height,
            background=self.background,
            strokes={oid: obj.copy() for oid, obj in self.strokes.items()},
            images={oid: obj.copy() for oid, obj in self.images.items()},
            texts={oid: obj.copy() for oid, obj in self.texts.items()},
            z_order=list(self.z_order),
        )

    # ---- mutation (the Document calls these; ops are the only writer)

    def add(self, obj: PageObject) -> None:
        """Put ``obj`` on top of the stack. Refuses an id already on this page."""
        self._refuse_known_id(obj.id)
        top = self.top_z()
        obj.z = 0 if top is None else top + 1
        self._store(obj)
        self.z_order.append(obj.id)

    def insert_above(self, obj: PageObject, ref_id: str) -> None:
        """Put ``obj`` directly above ``ref_id`` in the z-order, not on top.

        Refuses an id already on the page and a ``ref_id`` that is not on it,
        before changing anything. Every z after the insert is renumbered
        (``z`` is the position in ``z_order``).
        """
        self._refuse_known_id(obj.id)
        if ref_id not in self.z_order:
            raise DocumentError(f"unknown object {ref_id!r} on page {self.page_id!r}")
        self._store(obj)
        self.z_order.insert(self.z_order.index(ref_id) + 1, obj.id)
        self.restack(list(self.z_order))

    def _refuse_known_id(self, obj_id: str) -> None:
        existing = self.kind_of(obj_id)
        if existing is not None:
            raise DocumentError(
                f"id {obj_id!r} already exists on page {self.page_id!r} as {existing}"
            )

    def _store(self, obj: PageObject) -> None:
        if isinstance(obj, Stroke):
            self.strokes[obj.id] = obj
        elif isinstance(obj, ImageObject):
            self.images[obj.id] = obj
        else:
            self.texts[obj.id] = obj

    def remove(self, obj_id: str) -> PageObject:
        obj = self.get(obj_id)
        if obj is None:
            raise DocumentError(f"unknown object {obj_id!r} on page {self.page_id!r}")
        if isinstance(obj, Stroke):
            del self.strokes[obj_id]
        elif isinstance(obj, ImageObject):
            del self.images[obj_id]
        else:
            del self.texts[obj_id]
        self.z_order.remove(obj_id)
        return obj

    def clear(self) -> None:
        self.strokes.clear()
        self.images.clear()
        self.texts.clear()
        self.z_order.clear()

    def restack(self, order: list[str]) -> None:
        """Replace the draw order with ``order`` (a permutation) and renumber z 0..n-1."""
        if sorted(order) != sorted(self.z_order):
            raise DocumentError("restack needs a permutation of the page's ids")
        self.z_order = list(order)
        for z, oid in enumerate(self.z_order):
            obj = self.get(oid)
            assert obj is not None
            obj.z = z

    # ---- JSON

    def to_dict(self) -> dict[str, object]:
        return {
            "page_id": self.page_id,
            "width": self.width,
            "height": self.height,
            "background": self.background,
            "z_order": list(self.z_order),
            "strokes": {oid: self.strokes[oid].to_dict() for oid in self.stroke_order},
            "images": {oid: self.images[oid].to_dict() for oid in self.image_order},
            "texts": {oid: self.texts[oid].to_dict() for oid in self.text_order},
        }

    @staticmethod
    def _header(data: dict[str, object]) -> tuple[str, float, float, str]:
        page_id = data.get("page_id")
        if not isinstance(page_id, str) or page_id == "":
            raise ValueError("page_id must be a non-empty string")
        width = _float_field(data, "width", 1280.0)
        height = _float_field(data, "height", 800.0)
        background = data.get("background", "#f4f0e6")
        if not isinstance(background, str) or background == "":
            raise ValueError("background must be a non-empty string")
        return page_id, width, height, background

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Page:
        """Load a page in either shape: v1 (``z_order``) or v0 (three order lists)."""
        if "z_order" not in data:
            return cls.from_v0_dict(data)
        page_id, width, height, background = cls._header(data)
        strokes = _keyed(data.get("strokes"), "strokes", Stroke.from_dict)
        images = _keyed(data.get("images"), "images", ImageObject.from_dict)
        texts = _keyed(data.get("texts"), "texts", TextObject.from_dict)
        _refuse_shared_ids(page_id, strokes, images, texts)
        order = _id_list(data.get("z_order"), "z_order")
        known: dict[str, PageObject] = {**strokes, **images, **texts}
        if len(set(order)) != len(order):
            dupes = sorted({oid for oid in order if order.count(oid) > 1})
            raise DocumentError(f"page {page_id!r}: z_order repeats {', '.join(dupes)}")
        unknown = [oid for oid in order if oid not in known]
        if unknown:
            raise DocumentError(f"page {page_id!r}: z_order names unknown ids {unknown}")
        missing = [oid for oid in known if oid not in order]
        if missing:
            raise DocumentError(f"page {page_id!r}: z_order misses ids {missing}")
        page = cls(
            page_id=page_id,
            width=width,
            height=height,
            background=background,
            strokes=strokes,
            images=images,
            texts=texts,
            z_order=order,
        )
        zs = [known[oid].z for oid in order]
        if any(b <= a for a, b in zip(zs, zs[1:])):
            # Stored z disagrees with the list; the list is the draw order.
            page.restack(order)
        return page

    @classmethod
    def from_v0_dict(cls, data: dict[str, object]) -> Page:
        """Map a schema-v0 page to one z-order: images, then text, then strokes.

        That is the order ``export.page_to_svg`` drew v0 pages in. Within
        each kind the v0 order list wins; objects it misses follow in map order.
        """
        page_id, width, height, background = cls._header(data)
        strokes = _keyed(data.get("strokes"), "strokes", Stroke.from_dict)
        images = _keyed(data.get("images"), "images", ImageObject.from_dict)
        texts = _keyed(data.get("texts"), "texts", TextObject.from_dict)
        _refuse_shared_ids(page_id, strokes, images, texts)
        order: list[str] = []
        kinds: tuple[tuple[Collection[str], str], ...] = (
            (images, "image_order"),
            (texts, "text_order"),
            (strokes, "stroke_order"),
        )
        for objs, key in kinds:
            listed = [oid for oid in _id_list(data.get(key), key) if oid in objs]
            seen: set[str] = set()
            for oid in [*listed, *objs]:
                if oid not in seen:
                    seen.add(oid)
                    order.append(oid)
        page = cls(
            page_id=page_id,
            width=width,
            height=height,
            background=background,
            strokes=strokes,
            images=images,
            texts=texts,
            z_order=list(order),
        )
        page.restack(order)
        return page


_Obj = TypeVar("_Obj", Stroke, ImageObject, TextObject)


def _keyed(raw: object, what: str, parse: Callable[[dict[str, object]], _Obj]) -> dict[str, _Obj]:
    """Parse a per-kind map; each key must equal its object's id."""
    out: dict[str, _Obj] = {}
    for key, value in _object_dict(raw, what).items():
        obj = parse(value)
        if obj.id != key:
            raise ValueError(f"{what} entry keyed {key!r} has id {obj.id!r}")
        out[key] = obj
    return out


def _refuse_shared_ids(
    page_id: str,
    strokes: Collection[str],
    images: Collection[str],
    texts: Collection[str],
) -> None:
    shared = sorted(
        (set(strokes) & set(images)) | (set(strokes) & set(texts)) | (set(images) & set(texts))
    )
    if shared:
        raise DocumentError(f"page {page_id!r} uses the same id for two kinds: {', '.join(shared)}")
