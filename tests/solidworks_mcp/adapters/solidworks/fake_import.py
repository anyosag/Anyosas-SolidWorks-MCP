"""A fake SolidWorks that imports files: ``LoadFile4`` and the user's options.

Built on :mod:`fake_documents`: ``LoadFile4`` adds the document set in
:attr:`ImportApp.makes` (or returns None), recording the options in effect
when it ran; the documents it makes have solid and sheet bodies with mass
properties and boxes, and ``SaveAs3`` writes the file.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .fake_documents import FakeApp, FakeDocument

#: A 40 x 30 x 10 mm block, in metres: its box and volume.
BLOCK_BOX_M = (0.0, 0.0, 0.0, 0.04, 0.03, 0.01)
BLOCK_M3 = 0.04 * 0.03 * 0.01

#: The smallest good STEP file: its header, schema and end.
STEP_TEXT = (
    "ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 }'));\n"
    "ENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
)


def box_stl(path: Path, x: float, y: float, z: float, *, open_: bool = False) -> Path:
    """An ASCII STL of an x by y by z box at the origin (12 triangles, or 11 open)."""
    corners = [(i * x, j * y, k * z) for i in (0, 1) for j in (0, 1) for k in (0, 1)]

    def at(i: int, j: int, k: int) -> tuple[float, float, float]:
        return corners[i * 4 + j * 2 + k]

    quads = [
        (at(0, 0, 0), at(0, 1, 0), at(1, 1, 0), at(1, 0, 0)),
        (at(0, 0, 1), at(1, 0, 1), at(1, 1, 1), at(0, 1, 1)),
        (at(0, 0, 0), at(1, 0, 0), at(1, 0, 1), at(0, 0, 1)),
        (at(0, 1, 0), at(0, 1, 1), at(1, 1, 1), at(1, 1, 0)),
        (at(0, 0, 0), at(0, 0, 1), at(0, 1, 1), at(0, 1, 0)),
        (at(1, 0, 0), at(1, 1, 0), at(1, 1, 1), at(1, 0, 1)),
    ]
    triangles = [t for a, b, c, d in quads for t in ((a, b, c), (a, c, d))]
    if open_:
        triangles = triangles[:-1]
    lines = ["solid box"]
    for triangle in triangles:
        lines += ["facet normal 0 0 0", "outer loop"]
        lines += [f"vertex {p[0]} {p[1]} {p[2]}" for p in triangle]
        lines += ["endloop", "endfacet"]
    path.write_text("\n".join([*lines, "endsolid box", ""]), encoding="ascii")
    return path


def step_file(path: Path, text: str = STEP_TEXT) -> Path:
    """A STEP file at ``path`` (the smallest good one unless ``text``)."""
    path.write_text(text, encoding="ascii")
    return path


class ImportedBody:
    """An ``IBody2`` with mass properties (centre, volume or area, ...) and a box."""

    def __init__(
        self,
        name: str,
        measure: float = BLOCK_M3,
        box: tuple[float, ...] = BLOCK_BOX_M,
        faces: int = 6,
    ) -> None:
        self.Name = name
        self.measure = measure
        self.box = box
        self.faces = faces

    def GetMassProperties(self, _density: float) -> tuple[float, ...]:
        return (0.02, 0.015, 0.005, self.measure, 0.0038)

    def GetBodyBox(self) -> tuple[float, ...]:
        return self.box

    def GetFaceCount(self) -> int:
        return self.faces


class ImportedDocument(FakeDocument):
    """A document ``LoadFile4`` made: unsaved, with solid and sheet bodies."""

    def __init__(
        self,
        app: FakeApp,
        title: str,
        solids: list[ImportedBody] | None = None,
        sheets: list[ImportedBody] | None = None,
        doc_type: int = 1,
    ) -> None:
        super().__init__(app, title, "", doc_type)
        self.solids = list(solids or [])
        self.sheets = list(sheets or [])
        #: What ``SaveAs3`` returns instead of writing (0 writes).
        self.save_error = 0

    def GetBodies2(self, kind: int, _visible_only: bool) -> tuple[ImportedBody, ...]:
        return tuple({0: self.solids, 1: self.sheets}.get(kind, []))

    def SaveAs3(self, path: str, _version: int, _options: int) -> int:
        if self.save_error:
            return self.save_error
        Path(path).write_bytes(b"part")
        self.path = path
        self.title = os.path.basename(path)
        return 0


class ImportApp(FakeApp):
    """``LoadFile4`` and the user preference calls, on top of :class:`FakeApp`."""

    def __init__(self) -> None:
        super().__init__()
        #: The user's options: 3D Interconnect on, assemblies as assemblies,
        #: STL as graphics in inches.
        self.toggles: dict[int, bool] = {691: True}
        self.integers: dict[int, int] = {579: 0, 208: 0, 210: 3}
        #: Options SolidWorks won't change.
        self.fixed: set[int] = set()
        #: The document ``LoadFile4`` makes; None makes nothing.
        self.makes: ImportedDocument | None = None
        self.load_error = 0
        self.raises: Exception | None = None
        self.loads: list[tuple[str, str, Any]] = []
        #: The options in effect when ``LoadFile4`` ran.
        self.during: tuple[dict[int, bool], dict[int, int]] | None = None

    def GetUserPreferenceToggle(self, pref: int) -> bool:
        return self.toggles.get(pref, False)

    def SetUserPreferenceToggle(self, pref: int, value: bool) -> bool:
        if pref not in self.fixed:
            self.toggles[pref] = bool(value)
        return True

    def GetUserPreferenceIntegerValue(self, pref: int) -> int:
        return self.integers.get(pref, 0)

    def SetUserPreferenceIntegerValue(self, pref: int, value: int) -> bool:
        if pref not in self.fixed:
            self.integers[pref] = int(value)
        return True

    def LoadFile4(self, path: str, args: str, data: Any, errors: Any) -> Any:
        self.loads.append((path, args, data))
        self.during = (dict(self.toggles), dict(self.integers))
        errors.value = self.load_error
        if self.raises is not None:
            raise self.raises
        if self.makes is not None:
            self.documents.append(self.makes)
            self.active = self.makes
        return self.makes
