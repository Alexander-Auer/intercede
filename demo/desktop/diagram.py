"""What the diagram shows, as plain data: the filters, the Mermaid text, and the Graphviz layout.

Nothing here draws or imports Qt, so it is tested on its own. The model is the one
``demo/classes.py`` reads from the package (``model()``), as the web page gets it.
"""

from __future__ import annotations

import ast
import json
import math
import re
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

Model = Mapping[str, Any]
Class = Mapping[str, Any]
Relation = Mapping[str, Any]

POINTS_PER_INCH = 72  # Graphviz sizes nodes in inches and places them in points


@dataclass
class Settings:
    """What to show; the same switches as the web page, with the same defaults."""

    members: bool = False  # the whole package reads best as names and arrows
    private: bool = False
    uses: bool = False
    exceptions: bool = True
    grouped: bool = True  # arrows between two areas drawn as one
    hidden: set[str] = field(default_factory=set)  # areas switched off


# -- what is drawn ------------------------------------------------------------------


def shown_classes(
    model: Model,
    settings: Settings,
    focus: str | None,
    only: set[str] | None = None,
) -> list[Class]:
    """The classes to draw: ``only`` those, a class and its neighbours, or what the filters let through."""
    if only is not None:
        return [c for c in model["classes"] if c["id"] in only]
    if focus:
        near = {focus}
        for r in model["relations"]:
            if r["kind"] == "uses" and not settings.uses:
                continue
            if r["from"] == focus:
                near.add(r["to"])
            if r["to"] == focus:
                near.add(r["from"])
        return [c for c in model["classes"] if c["id"] in near]
    return [
        c
        for c in model["classes"]
        if c["area"] not in settings.hidden
        and (settings.exceptions or c["kind"] != "exception")
    ]


def shown_relations(model: Model, ids: set[str], settings: Settings) -> list[Relation]:
    """The arrows between drawn classes; "uses" only when switched on."""
    return [
        r
        for r in model["relations"]
        if r["from"] in ids
        and r["to"] in ids
        and (r["kind"] != "uses" or settings.uses)
    ]


def short(model: Model, area: str) -> str:
    """An area without the package's name in front."""
    package = model["package"]
    return area if area == package else area[len(package) + 1 :]


@dataclass(frozen=True)
class Member:
    """One line of a class box: a field or a method, as Python writes it."""

    text: str
    static: bool = False  # drawn underlined, as UML does


def members(cls: Class, settings: Settings) -> list[Member]:
    """The member lines of a class box; none unless members are shown."""
    if not settings.members:
        return []
    lines = []
    for f in cls["fields"]:
        if f["private"] and not settings.private:
            continue
        typed = f": {f['type']}" if f["type"] else ""
        lines.append(Member(f"{'-' if f['private'] else '+'}{f['name']}{typed}"))
    for m in cls["methods"]:
        if m["private"] and not settings.private:
            continue
        returns = f" {m['returns']}" if m["returns"] and m["returns"] != "None" else ""
        prefix = f"{'-' if m['private'] else '+'}{'async ' if m['async'] else ''}"
        text = f"{prefix}{m['name']}({', '.join(m['parameters'])}){returns}"
        lines.append(Member(text, static=m["static"]))
    return lines


# -- Mermaid text, as the web page writes it --------------------------------------------

# Mermaid would read ~ as a generic, __ and * as markdown, and { } " < > as syntax, so
# those go in as its entity codes.
_ENTITIES = {
    "~": "#126;",
    "_": "#95;",
    "*": "#42;",
    "{": "#123;",
    "}": "#125;",
    '"': "#34;",
    "<": "#60;",
    ">": "#62;",
}
_ARROWS = {
    "inherits": "<|--",
    "implements": "<|..",
    "holds": "-->",
    "uses": "..>",
    "calls": "-->",  # a traced call's path
}


def _mermaid(s: str) -> str:
    return re.sub(r'[~_*{}"<>]', lambda m: _ENTITIES[m.group()], str(s))


def mermaid_text(
    model: Model,
    classes: Sequence[Class],
    relations: Sequence[Relation],
    settings: Settings,
) -> str:
    """The Mermaid text of what is drawn, the same as the web page's Copy gives."""
    out = ["classDiagram", "direction TB"]
    for area, inside in _by_area(classes).items():
        namespace = re.sub(r"[^\w.]+", "_", short(model, area))
        out.append(f"namespace {namespace} {{")
        for c in inside:
            out.append(f'  class {c["id"]}["{c["name"]}"] {{')
            if c["kind"] != "class":
                out.append(f"    <<{c['kind']}>>")
            for line in members(c, settings):
                out.append(f"    {_mermaid(line.text)}{'$' if line.static else ''}")
            out.append("  }")
        out.append("}")
    for r in relations:
        # inherits and implements point from the general to the special in Mermaid
        a, b = _ends(r)
        label = f" : {_mermaid(r['label'])}" if r.get("label") else ""
        out.append(f"{a} {_ARROWS[r['kind']]} {b}{label}")
    return "\n".join(out)


def _by_area(classes: Iterable[Class]) -> dict[str, list[Class]]:
    areas: dict[str, list[Class]] = {}
    for c in classes:
        areas.setdefault(c["area"], []).append(c)
    return areas


def _ends(r: Relation) -> tuple[str, str]:
    """The relation's ends with the general one first: it is drawn above."""
    if r["kind"] in ("inherits", "implements"):
        return r["to"], r["from"]
    return r["from"], r["to"]


# -- the Graphviz layout ----------------------------------------------------------------


@dataclass(frozen=True)
class Box:
    """A rectangle in the drawing's points, y downwards."""

    x: float
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class Edge:
    """An arrow as laid out: its relation, and a cubic Bézier path from the general end."""

    relation: Relation
    points: tuple[tuple[float, float], ...]  # 1 + 3n control points
    label_at: tuple[float, float] | None


# -- areas inside areas, and arrows between them --------------------------------------


@dataclass(frozen=True)
class Frame:
    """A frame drawn around an area's classes, inside the frame of the area it is part of.

    A package that holds no classes of its own gets a frame only when it holds two
    areas or more, so related areas are drawn together.
    """

    name: str  # the area, or the package, in full
    title: str  # its name inside its parent's frame
    parent: str | None


def frames(model: Model, classes: Iterable[Class]) -> dict[str, Frame]:
    """The frames to draw around ``classes``, parents before their children."""
    package = model["package"]
    own = {c["area"] for c in classes}
    below: dict[str, set[str]] = {}  # a package -> the packages right under it
    for area in own - {package}:
        parts = short(model, area).split(".")
        for i in range(1, len(parts)):
            parent = f"{package}.{'.'.join(parts[:i])}"
            below.setdefault(parent, set()).add(f"{parent}.{parts[i]}")
    kept = own | {name for name, under in below.items() if len(under) > 1}

    result: dict[str, Frame] = {}
    for name in sorted(kept, key=lambda n: (n.count("."), n)):
        parent = None
        if name != package:
            ancestors = short(model, name).split(".")[:-1]
            for i in range(len(ancestors), 0, -1):
                candidate = f"{package}.{'.'.join(ancestors[:i])}"
                if candidate in kept:
                    parent = candidate
                    break
        title = name[len(parent) + 1 :] if parent else short(model, name)
        result[name] = Frame(name, title, parent)
    return result


def _inside(area: str, other: str) -> bool:
    return area.startswith(other + ".")


def group_arrows(
    classes: Sequence[Class], relations: Sequence[Relation]
) -> list[Relation]:
    """The arrows to draw: those between two areas as one per pair of areas and kind.

    Arrows of the same kind from one area to another are drawn as one, between the
    two areas' frames and labelled with how many it stands for; the ones it stands
    for are its ``grouped``. An arrow within an area, between an area and one inside
    it, or alone of its kind between two areas is drawn as it is.
    """
    area = {c["id"]: c["area"] for c in classes}
    pairs: dict[tuple[str, str, str], list[Relation]] = {}
    for r in relations:
        a, b = area[r["from"]], area[r["to"]]
        if a != b and not _inside(a, b) and not _inside(b, a):
            pairs.setdefault((a, b, r["kind"]), []).append(r)
    drawn: list[Relation] = []
    done: set[tuple[str, str, str]] = set()
    for r in relations:
        key = (area[r["from"]], area[r["to"]], r["kind"])
        same = pairs.get(key, [r])
        if len(same) == 1:
            drawn.append(r)
        elif key not in done:
            done.add(key)
            drawn.append(
                {
                    "kind": r["kind"],
                    "from": r["from"],
                    "to": r["to"],
                    "label": f"×{len(same)}",
                    "grouped": tuple(same),
                }
            )
    return drawn


@dataclass(frozen=True)
class Layout:
    """Where everything goes; computed by Graphviz, drawn by the window."""

    width: float
    height: float
    nodes: dict[str, Box]
    edges: list[Edge]
    areas: dict[str, Box]  # area name -> its frame


def dot_text(
    model: Model,
    classes: Sequence[Class],
    relations: Sequence[Relation],
    sizes: Mapping[str, tuple[float, float]],
    texts: Mapping[str, tuple[float, float]] | None = None,
) -> str:
    """The Graphviz input: each area a cluster, each class a box of the size it is drawn.

    An area inside another (``a.b`` in ``a``) is drawn inside its frame, as ``frames``
    says. Graphviz only keeps room for the areas' titles and the arrows' labels; the
    window writes them, so their sizes are the window's (an empty label of that size).
    An arrow from ``group_arrows`` that stands for several is drawn from frame to frame.

    Args:
        model: The diagram's model.
        classes: The classes drawn.
        relations: The arrows drawn, maybe grouped by ``group_arrows``.
        sizes: Each class's box, in points, as the window will draw it.
        texts: The size of each title and label, by its text, in points.

    Returns:
        The text for ``dot``; the arrows are written in the order of ``relations``.
    """
    texts = texts or {}

    def room(text: str) -> str:
        w, h = texts.get(text, (0.0, 0.0))
        return (
            f'<<TABLE BORDER="0" CELLPADDING="0" CELLSPACING="0" FIXEDSIZE="TRUE" '
            f'WIDTH="{max(1, math.ceil(w))}" HEIGHT="{max(1, math.ceil(h))}">'
            "<TR><TD></TD></TR></TABLE>>"
        )

    out = [
        "digraph classes {",
        "  graph [rankdir=TB, nodesep=0.35, ranksep=0.55, pad=0.2, labeljust=l, "
        "compound=true];",
        '  node [shape=box, fixedsize=true, label=""];',
        "  edge [dir=none, fontsize=10];",
    ]
    shown = frames(model, classes)
    cluster = {name: f"cluster_{number}" for number, name in enumerate(shown)}
    inside = _by_area(classes)

    def write(name: str, indent: str) -> None:
        out.append(f"{indent}subgraph {cluster[name]} {{")
        out.append(
            f"{indent}  graph [label={room(shown[name].title)}, id={_quote(name)}];"
        )
        for c in inside.get(name, []):
            w, h = sizes[c["id"]]
            out.append(
                f"{indent}  {c['id']} [width={w / POINTS_PER_INCH:.3f}, "
                f"height={h / POINTS_PER_INCH:.3f}];"
            )
        for child in (f for f in shown.values() if f.parent == name):
            write(child.name, indent + "  ")
        out.append(f"{indent}}}")

    for top in (f for f in shown.values() if f.parent is None):
        write(top.name, "  ")
    area = {c["id"]: c["area"] for c in classes}
    for r in relations:
        a, b = _ends(r)
        attributes = []
        if r.get("label"):
            attributes.append(f"label={room(r['label'])}")
        if r.get("grouped"):  # from frame to frame
            attributes.append(f"ltail={cluster[area[a]]}, lhead={cluster[area[b]]}")
        listed = f" [{', '.join(attributes)}]" if attributes else ""
        out.append(f"  {a} -> {b}{listed};")
    out.append("}")
    return "\n".join(out)


def _quote(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def run_dot(text: str, dot: str = "dot") -> str:
    """Lay out ``text`` with Graphviz; its JSON output, for ``parse_layout``.

    Raises:
        RuntimeError: Graphviz failed.
    """
    done = subprocess.run(  # noqa: S603  (Graphviz, with our own text)
        [dot, "-Tjson"], input=text, capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or f"dot exited {done.returncode}")
    return done.stdout


def parse_layout(output: str, relations: Sequence[Relation]) -> Layout:
    """Read Graphviz's JSON output; y is turned to point downwards.

    Args:
        output: What ``dot -Tjson`` wrote for the text of ``dot_text``.
        relations: The relations given to ``dot_text``, in the same order.
    """
    graph = json.loads(output)
    _, _, width, height = (float(v) for v in graph["bb"].split(","))

    def point(x: float, y: float) -> tuple[float, float]:
        return x, height - y

    nodes: dict[str, Box] = {}
    areas: dict[str, Box] = {}
    for obj in graph.get("objects", []):
        if "bb" in obj:  # a cluster
            x0, y0, x1, y1 = (float(v) for v in obj["bb"].split(","))
            areas[obj.get("id", obj["name"])] = Box(x0, height - y1, x1 - x0, y1 - y0)
        elif "pos" in obj:
            cx, cy = (float(v) for v in obj["pos"].split(","))
            w = float(obj["width"]) * POINTS_PER_INCH
            h = float(obj["height"]) * POINTS_PER_INCH
            x, y = point(cx, cy)
            nodes[obj["name"]] = Box(x - w / 2, y - h / 2, w, h)
    edges = []
    for relation, edge in zip(relations, graph.get("edges", []), strict=True):
        points = tuple(
            point(*(float(v) for v in part.split(",")))
            for part in edge["pos"].split()
            if not part.startswith(("s,", "e,"))
        )
        label_at = None
        if "lp" in edge:
            label_at = point(*(float(v) for v in edge["lp"].split(",")))
        edges.append(Edge(relation, points, label_at))
    return Layout(width, height, nodes, edges, areas)


def direct_edge(relation: Relation, boxes: Mapping[str, Box]) -> Edge:
    """An arrow drawn straight between two boxes, without a layout: one of a group.

    It leaves the general end (as ``Edge`` does) from the side facing the other box,
    or, for two boxes side by side, from the top of both, curving over them.
    """
    a, b = _ends(relation)
    one, two = boxes[a], boxes[b]
    x1, x2 = one.x + one.w / 2, two.x + two.w / 2
    if one.y + one.h <= two.y:  # one above two
        y1, y2 = one.y + one.h, two.y
    elif two.y + two.h <= one.y:  # one below two
        y1, y2 = one.y, two.y + two.h
    else:  # side by side: up and over
        y1, y2 = one.y, two.y
        lift = min(y1, y2) - max(40.0, abs(x2 - x1) / 4)
        points = ((x1, y1), (x1, lift), (x2, lift), (x2, y2))
        return Edge(
            relation, points, _halfway(points) if relation.get("label") else None
        )
    bend = (y2 - y1) / 2
    points = ((x1, y1), (x1, y1 + bend), (x2, y2 - bend), (x2, y2))
    return Edge(relation, points, _halfway(points) if relation.get("label") else None)


def _halfway(points: Sequence[tuple[float, float]]) -> tuple[float, float]:
    """The middle of a cubic Bézier curve."""
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = points
    return (x0 + 3 * x1 + 3 * x2 + x3) / 8, (y0 + 3 * y1 + 3 * y2 + y3) / 8


# -- a traced call ----------------------------------------------------------------------------


def function_source(text: str, first: int) -> tuple[str, int]:
    """The function that starts at line ``first`` of a file: its text, and its first line.

    Found with ``ast``, so a signature over several lines, a nested function and the
    decorators are all where Python sees them.
    """
    lines = text.splitlines()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        tree = None
    for node in ast.walk(tree) if tree is not None else ():
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            start = min(
                [node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))]
            )
            if start == first and node.end_lineno is not None:
                return "\n".join(lines[start - 1 : node.end_lineno]), start
    return "\n".join(lines[first - 1 : first + 30]), first


def trace_path(
    model: Model, nodes: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """The classes a traced call went through, and its calls between them.

    Args:
        model: The diagram's model.
        nodes: The calls ``trace.py`` recorded.

    Returns:
        Each class's place on the path (from 1, in the order the call reached it),
        and one ``calls`` relation per caller and callee, labelled with the methods
        called. A module function is passed through: its calls are its caller's.
    """
    by_name = {(c["module"], c["name"]): c["id"] for c in model["classes"]}
    of_node: dict[int, str] = {}
    order: dict[str, int] = {}
    for node in sorted(nodes, key=lambda n: n["step_in"]):
        if node["kind"] != "call" or "." not in node["qualname"]:
            continue
        cid = by_name.get((node["module"], node["qualname"].split(".")[0]))
        if cid is None:
            continue
        of_node[node["id"]] = cid
        order.setdefault(cid, len(order) + 1)
    by_id = {n["id"]: n for n in nodes}
    called: dict[tuple[str, str], list[str]] = {}
    for number, cid in of_node.items():
        parent = by_id[number]["parent"]
        while parent is not None and parent not in of_node:
            parent = by_id[parent]["parent"]
        if parent is not None and of_node[parent] != cid:
            method = by_id[number]["qualname"].split(".")[1]
            names = called.setdefault((of_node[parent], cid), [])
            if method not in names:
                names.append(method)
    calls = [
        {"kind": "calls", "from": a, "to": b, "label": _methods(names)}
        for (a, b), names in sorted(
            called.items(), key=lambda p: (order[p[0][0]], order[p[0][1]])
        )
    ]
    return order, calls


def _methods(names: list[str]) -> str:
    """The methods one class called on another, for the arrow between them."""
    shown = ", ".join(names[:3])
    return shown + (f" +{len(names) - 3}" if len(names) > 3 else "")
