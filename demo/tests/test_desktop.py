"""The desktop class diagram's data: what is drawn, the Mermaid text, and the Graphviz layout.

The window itself is tested in ``test_desktop_window.py``, where Qt is installed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from demo.desktop import diagram as d

DEMO = Path(__file__).resolve().parents[1]


def _graphviz() -> str | None:
    """A Graphviz as recent as the app is installed with (12), or None.

    Older ones place an arrow drawn between two frames wrongly.
    """
    for dot in (str(Path(sys.prefix) / "bin" / "dot"), shutil.which("dot")):
        if dot and os.access(dot, os.X_OK):
            said = subprocess.run(  # noqa: S603  (Graphviz, asked its version)
                [dot, "-V"], capture_output=True, text=True, check=False
            ).stderr
            version = re.search(r"version (\d+)", said)
            if version and int(version.group(1)) >= 12:
                return dot
    return None


GRAPHVIZ = _graphviz()


def _class(cid: str, name: str, area: str, kind: str = "class", **extra) -> dict:
    return {
        "id": cid,
        "name": name,
        "area": area,
        "kind": kind,
        "module": area,
        "fields": extra.get("fields", []),
        "methods": extra.get("methods", []),
    }


@pytest.fixture
def model() -> dict:
    return {
        "package": "pkg",
        "areas": [{"name": "pkg.a", "doc": ""}, {"name": "pkg.b", "doc": ""}],
        "classes": [
            _class("c0", "Base", "pkg.a", "protocol"),
            _class(
                "c1",
                "Impl",
                "pkg.a",
                fields=[
                    {"name": "x", "type": "int", "private": False},
                    {"name": "_y", "type": "", "private": True},
                ],
                methods=[
                    {
                        "name": "run",
                        "private": False,
                        "async": True,
                        "static": False,
                        "parameters": ["a"],
                        "returns": "None",
                    },
                    {
                        "name": "make",
                        "private": False,
                        "async": False,
                        "static": True,
                        "parameters": [],
                        "returns": "Impl",
                    },
                ],
            ),
            _class("c2", "Part", "pkg.b"),
            _class("c3", "Oops", "pkg.b", "exception"),
        ],
        "relations": [
            {"kind": "implements", "from": "c1", "to": "c0"},
            {"kind": "holds", "from": "c1", "to": "c2", "label": "_part"},
            {"kind": "uses", "from": "c2", "to": "c3"},
        ],
    }


def test_filters_pick_classes_as_the_web_page_does(model):
    settings = d.Settings()
    assert [c["id"] for c in d.shown_classes(model, settings, None)] == [
        "c0",
        "c1",
        "c2",
        "c3",
    ]
    settings.exceptions = False
    settings.hidden = {"pkg.a"}
    assert [c["id"] for c in d.shown_classes(model, settings, None)] == ["c2"]
    # a focus ignores the filters, and "uses" counts only when shown
    assert [c["id"] for c in d.shown_classes(model, d.Settings(), "c2")] == ["c1", "c2"]
    assert [c["id"] for c in d.shown_classes(model, d.Settings(uses=True), "c2")] == [
        "c1",
        "c2",
        "c3",
    ]
    ids = {"c1", "c2", "c3"}
    assert [r["kind"] for r in d.shown_relations(model, ids, d.Settings())] == ["holds"]
    assert len(d.shown_relations(model, ids, d.Settings(uses=True))) == 2


def test_members_are_written_as_python_does(model):
    impl = model["classes"][1]
    assert d.members(impl, d.Settings()) == []
    lines = d.members(impl, d.Settings(members=True))
    assert [m.text for m in lines] == ["+x: int", "+async run(a)", "+make() Impl"]
    assert [m.static for m in lines] == [False, False, True]
    assert "-_y" in [
        m.text for m in d.members(impl, d.Settings(members=True, private=True))
    ]


def test_the_mermaid_text_is_the_web_pages(model):
    settings = d.Settings(members=True)
    classes = d.shown_classes(model, settings, None)
    relations = d.shown_relations(model, {c["id"] for c in classes}, settings)
    text = d.mermaid_text(model, classes, relations, settings)
    assert text.splitlines()[:4] == [
        "classDiagram",
        "direction TB",
        "namespace a {",
        '  class c0["Base"] {',
    ]
    assert "    <<protocol>>" in text
    assert "    +make() Impl$" in text  # static, as Mermaid marks it
    assert "c0 <|.. c1" in text  # the general end first
    assert "c1 --> c2 : #95;part" in text  # Mermaid's syntax characters as entities


@pytest.mark.skipif(shutil.which("dot") is None, reason="Graphviz is not installed")
def test_graphviz_places_boxes_of_the_size_they_are_drawn(model):
    settings = d.Settings()
    classes = d.shown_classes(model, settings, None)
    relations = d.shown_relations(model, {c["id"] for c in classes}, settings)
    sizes = {c["id"]: (100.0 + 10 * i, 40.0) for i, c in enumerate(classes)}
    text = d.dot_text(
        model, classes, relations, sizes, {"a": (30, 16), "_part": (40, 14)}
    )
    layout = d.parse_layout(d.run_dot(text), relations)

    for cid, (w, h) in sizes.items():
        box = layout.nodes[cid]
        assert (round(box.w, 1), round(box.h, 1)) == (w, h)
        assert 0 <= box.x and box.x + box.w <= layout.width
    assert [e.relation for e in layout.edges] == relations
    assert set(layout.areas) == {"pkg.a", "pkg.b"}
    # y points down: the protocol is above the class that implements it
    assert layout.nodes["c0"].y < layout.nodes["c1"].y
    holds = layout.edges[1]
    assert holds.label_at is not None and len(holds.points) % 3 == 1


@pytest.fixture
def nested() -> dict:
    """Two areas inside a package that has no classes, one beside them, one inside one."""
    return {
        "package": "pkg",
        "areas": [
            {"name": n, "doc": ""}
            for n in ("pkg.x.one", "pkg.x.two", "pkg.x.two.deep", "pkg.y")
        ],
        "classes": [
            _class("p1", "Readable", "pkg.y", "protocol"),
            _class("p2", "Writable", "pkg.y", "protocol"),
            _class("a1", "OneReader", "pkg.x.one"),
            _class("a2", "OneWriter", "pkg.x.one"),
            _class("b1", "TwoReader", "pkg.x.two"),
            _class("b2", "Deep", "pkg.x.two.deep"),
        ],
        "relations": [
            {"kind": "implements", "from": "a1", "to": "p1"},
            {"kind": "implements", "from": "a2", "to": "p1"},
            {"kind": "implements", "from": "a2", "to": "p2"},
            {"kind": "implements", "from": "b1", "to": "p1"},
            {"kind": "holds", "from": "a1", "to": "a2", "label": "_w"},
            {"kind": "holds", "from": "b2", "to": "b1", "label": "_r"},
            {"kind": "holds", "from": "b2", "to": "b1", "label": "_r2"},
            {"kind": "holds", "from": "b1", "to": "b2", "label": "_d"},
            {"kind": "holds", "from": "b1", "to": "b2", "label": "_d2"},
        ],
    }


def test_an_area_is_framed_inside_the_area_it_is_part_of(nested):
    frames = d.frames(nested, nested["classes"])
    assert {name: (f.title, f.parent) for name, f in frames.items()} == {
        "pkg.y": ("y", None),
        "pkg.x": ("x", None),  # no classes of its own, but holds two areas
        "pkg.x.one": ("one", "pkg.x"),
        "pkg.x.two": ("two", "pkg.x"),
        "pkg.x.two.deep": ("deep", "pkg.x.two"),
    }
    # a package around a single area is not framed
    alone = [c for c in nested["classes"] if c["area"] != "pkg.x.two"]
    alone = [c for c in alone if c["area"] != "pkg.x.two.deep"]
    assert d.frames(nested, alone)["pkg.x.one"] == d.Frame("pkg.x.one", "x.one", None)
    assert "pkg.x" not in d.frames(nested, alone)


def test_arrows_between_two_areas_are_drawn_as_one(nested):
    drawn = d.group_arrows(nested["classes"], nested["relations"])
    grouped = [r for r in drawn if r.get("grouped")]
    assert len(grouped) == 1
    assert grouped[0]["kind"] == "implements" and grouped[0]["label"] == "×3"
    assert [(r["from"], r["to"]) for r in grouped[0]["grouped"]] == [
        ("a1", "p1"),
        ("a2", "p1"),
        ("a2", "p2"),
    ]
    # alone of its kind between its areas, within an area, or into an area inside
    # its own: each drawn as it is
    assert [r for r in drawn if not r.get("grouped")] == nested["relations"][3:]


@pytest.mark.skipif(GRAPHVIZ is None, reason="Graphviz 12 or newer is not installed")
def test_graphviz_draws_areas_inside_areas_and_grouped_arrows_between_them(nested):
    classes = nested["classes"]
    drawn = d.group_arrows(classes, nested["relations"])
    sizes = {c["id"]: (90.0, 36.0) for c in classes}
    text = d.dot_text(nested, classes, drawn, sizes)
    layout = d.parse_layout(d.run_dot(text, GRAPHVIZ or "dot"), drawn)

    def within(inner: d.Box, outer: d.Box) -> bool:
        return (
            outer.x <= inner.x
            and inner.x + inner.w <= outer.x + outer.w
            and outer.y <= inner.y
            and inner.y + inner.h <= outer.y + outer.h
        )

    areas = layout.areas
    assert set(areas) == {"pkg.x", "pkg.x.one", "pkg.x.two", "pkg.x.two.deep", "pkg.y"}
    assert within(areas["pkg.x.one"], areas["pkg.x"])
    assert within(areas["pkg.x.two.deep"], areas["pkg.x.two"])
    assert within(layout.nodes["b2"], areas["pkg.x.two.deep"])
    # the grouped arrow ends at the frames, not inside them at a class
    group = next(e for e in layout.edges if e.relation.get("grouped"))
    start, end = group.points[0][1], group.points[-1][1]
    one, protocols = areas["pkg.x.one"], areas["pkg.y"]
    assert abs(start - (protocols.y + protocols.h)) < 3  # leaves the protocols' frame
    assert abs(end - one.y) < 3  # and reaches the frame of the area implementing them


def test_an_arrow_of_a_group_is_drawn_from_box_to_box():
    boxes = {
        "low": d.Box(0, 200, 80, 30),
        "high": d.Box(300, 0, 80, 30),
        "beside": d.Box(500, 205, 80, 30),
    }
    implements = {"kind": "implements", "from": "low", "to": "high"}
    edge = d.direct_edge(implements, boxes)
    # from the general end, the protocol above, to the top of the class below
    assert edge.points[0] == (340, 30) and edge.points[-1] == (40, 200)
    assert len(edge.points) == 4 and edge.label_at is None
    holds = {"kind": "holds", "from": "low", "to": "beside", "label": "_x"}
    edge = d.direct_edge(holds, boxes)
    (x0, y0), (_, top), _, (x3, y3) = edge.points
    assert (x0, y0, x3, y3) == (40, 200, 540, 205) and top < 200  # up and over
    assert edge.label_at is not None and edge.label_at[1] < 200


def test_the_model_is_the_same_each_time_the_code_is_read():
    """The window keeps layouts by their input: the same code must give the same model."""
    pytest.importorskip("intercede")  # read by the checkout's Python, not the app's
    read = [
        subprocess.run(  # noqa: S603  (constant input)
            [
                sys.executable,
                str(DEMO / "desktop" / "extract.py"),
                str(DEMO / "classes.py"),
            ],
            capture_output=True,
            check=True,
            text=True,
        ).stdout
        for _ in range(2)
    ]
    assert read[0] == read[1]
    assert json.loads(read[0])["sources"]


SOURCE = """import functools


class Thing:
    @functools.cache
    async def long(
        self,
        a: int,
    ) -> int:
        def inner() -> int:
            return a

        return inner()

    def after(self) -> None:
        pass
"""


def test_a_function_is_found_whole_from_its_first_line():
    text, first = d.function_source(
        SOURCE, 5
    )  # the decorator's line, as Python records it
    assert first == 5
    assert text.splitlines()[0].strip() == "@functools.cache"
    assert (
        text.splitlines()[-1].strip() == "return inner()"
    )  # past the signature's lines
    inner, _ = d.function_source(SOURCE, 10)
    assert inner.splitlines() == ["        def inner() -> int:", "            return a"]


def _node(number, parent, qualname, module="pkg.a", kind="call"):
    return {
        "id": number,
        "parent": parent,
        "kind": kind,
        "qualname": qualname,
        "module": module,
        "step_in": number,
    }


def test_a_traced_path_numbers_the_classes_and_names_the_calls(model):
    nodes = [
        _node(0, None, "Impl.run"),
        _node(1, 0, "helper"),  # a module function: its calls are Impl's
        _node(2, 1, "Part.make", module="pkg.b"),
        _node(3, 2, "Part.check", module="pkg.b"),  # within one class: no arrow
        _node(4, 0, "Part.save", module="pkg.b"),
        _node(5, 0, "sbatch", kind="command"),
    ]
    order, calls = d.trace_path(model, nodes)
    assert order == {"c1": 1, "c2": 2}
    assert calls == [{"kind": "calls", "from": "c1", "to": "c2", "label": "make, save"}]


needs_monitoring = pytest.mark.skipif(
    sys.version_info < (3, 12), reason="tracing needs sys.monitoring"
)


@needs_monitoring
def test_a_call_is_followed_through_the_backend_and_back():
    """The fake needs no resource, so it always runs; the stacks are traced the same way."""
    pytest.importorskip("intercede")

    def trace(*args: str) -> dict:
        done = subprocess.run(  # noqa: S603  (constant input)
            [sys.executable, str(DEMO / "desktop" / "trace.py"), *args],
            capture_output=True,
            check=True,
            text=True,
            cwd=DEMO.parent,
        )
        return json.loads(done.stdout)

    listed = {b["name"]: b for b in trace("--list")["backends"]}
    assert listed["fake"]["running"] is True
    assert {"submit", "get_status"} <= set(listed["fake"]["operations"])
    run = trace("fake", "submit")
    nodes = {n["id"]: n for n in run["nodes"]}
    roots = [n for n in nodes.values() if n["parent"] is None]
    assert [n["name"] for n in roots] == [f"{run['class']}.submit"]
    assert all("end" in n for n in nodes.values())  # every call returned
    assert all(n["step_in"] < n["step_out"] for n in nodes.values())
    assert run["result"].startswith("Submission(")


def test_a_backend_that_cannot_be_imported_is_listed_with_why(monkeypatch):
    """One backend missing a dependency leaves the others to trace."""
    pytest.importorskip("intercede")
    from demo.desktop import trace

    class_of = trace._class_of

    def broken(kind: str) -> type:
        if kind == trace.FAKE:
            return class_of(kind)
        raise ModuleNotFoundError("No module named 'httpx'")

    monkeypatch.setattr(trace, "_class_of", broken)
    listed = {b["name"]: b for b in trace.available()}
    assert listed["fake"]["operations"]
    stacks = [b for name, b in listed.items() if name != "fake"]
    assert stacks, "the checkout's stacks are listed"
    assert all(not b["operations"] and "httpx" in b["problem"] for b in stacks)


@needs_monitoring
def test_what_leaves_the_process_is_recorded_under_the_call_that_sent_it(
    tmp_path, monkeypatch
):
    import asyncio
    import importlib.util

    from demo.desktop import trace

    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", asyncio.create_subprocess_exec
    )
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "work.py").write_text(
        "import asyncio\n\n"
        "async def run():\n"
        "    process = await asyncio.create_subprocess_exec(\n"
        "        'echo', 'hi', stdout=asyncio.subprocess.PIPE\n"
        "    )\n"
        "    out, _ = await process.communicate()\n"
        "    return out\n"
    )
    spec = importlib.util.spec_from_file_location("pkg_work", package / "work.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    recorder = trace.Recorder(package)
    trace.watch_processes(recorder)
    with recorder:
        asyncio.run(module.run())

    run, command = recorder.nodes
    assert (run["name"], run["returned"]) == ("run", "b'hi\\n'")
    assert command["kind"] == "command" and command["name"] == "echo hi"
    assert command["parent"] == run["id"] and command["call_line"] == 4
    assert command["returned"] == "exit 0: hi"


@needs_monitoring
def test_a_request_made_in_a_thread_is_recorded_under_its_call(tmp_path, monkeypatch):
    """What an XML-RPC client does: http.client, in a thread the call waits for."""
    import asyncio
    import http.client
    import importlib.util
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from demo.desktop import trace

    for name in ("send", "getresponse"):  # put back after the test
        monkeypatch.setattr(
            http.client.HTTPConnection, name, getattr(http.client.HTTPConnection, name)
        )

    class Answers(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Length", "9")
            self.end_headers()
            self.wfile.write(b"<answer/>")

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Answers)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/rpc"
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "work.py").write_text(
        "import asyncio, urllib.request\n\n"
        "def ask(url):\n"
        "    with urllib.request.urlopen(url, data=b'<call/>') as response:\n"
        "        return response.read()\n\n"
        "async def run(url):\n"
        "    return await asyncio.to_thread(ask, url)\n"
    )
    spec = importlib.util.spec_from_file_location("pkg_asks", package / "work.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    recorder = trace.Recorder(package)
    trace.watch_blocking_http(recorder)
    try:
        with recorder:
            answer = asyncio.run(module.run(url))
    finally:
        server.shutdown()
        server.server_close()

    assert answer == b"<answer/>"  # read by the caller, as without the trace
    nodes = {n["name"]: n for n in recorder.nodes}
    request = nodes[f"POST {url.replace('/rpc', '')}/rpc"]
    assert (request["kind"], request["sent"]) == ("request", "<call/>")
    assert (request["returned"], request["detail"]) == ("200 OK", "<answer/>")
    assert request["parent"] == nodes["ask"]["id"]  # under the call, across the thread


def test_no_credential_of_any_kind_shows_in_a_trace(capsys):
    pytest.importorskip("intercede")
    import base64

    from demo.desktop import trace
    from intercede.auth.models import APIKey

    secret = "an-api-secret-that-must-never-show"  # noqa: S105  (a fake)
    trace.never_shown(APIKey(key="dirac", secret=secret))
    body = f"<param><string>dirac:{secret}</string></param>"
    trace.show({"nodes": [{"sent": body}]})  # as main() prints a trace for the app
    shown = capsys.readouterr().out
    assert secret not in shown
    assert base64.b64encode(secret.encode()).decode() not in shown
