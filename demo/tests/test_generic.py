"""The demo knows no backend: each comes from interCEde's code and its stacks.

A backend added to interCEde, with its stack in tests/integration/stacks.yml,
must appear on the board and in the dry run without a change to the demo. These
tests hold the demo to that.
"""

from __future__ import annotations

import asyncio
import re
import threading
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from demo import build, doors, dryrun
from demo.columns import Columns
from demo.events import Bus
from demo.tracing import Tracer, traced_backend
from intercede import SubmissionSpec, registry

DEMO = Path(__file__).parents[1]


def _names() -> set[str]:
    """What names a backend: its kind, its scheduler's name, and their classes."""
    available = registry.available()
    composed = {
        kind
        for model in build.composed_models()
        for kind in build.registry_choices(model, "kind")
    }
    kinds = set(available["backend"]) - composed - {"fake"}
    names = kinds | set(available["scheduler"])
    for group, chosen in (
        ("backend", kinds | composed),
        ("scheduler", available["scheduler"]),
    ):
        names |= {registry._load(group, name).__name__ for name in chosen}
    return names


def test_no_backend_is_named_in_the_demo():
    pattern = re.compile(
        r"(?<![\w-])(" + "|".join(map(re.escape, sorted(_names()))) + r")(?![\w-])",
        re.IGNORECASE,
    )
    code = [
        path
        for suffix in ("*.py", "*.js", "*.html", "*.css")
        for path in DEMO.rglob(suffix)
        # vendor/: third-party code shipped as it is, not the demo's own; .pixi: an
        # environment (the desktop app's)
        if not {"tests", "vendor", ".pixi"} & set(path.relative_to(DEMO).parts)
    ]
    named = [
        f"{path.relative_to(DEMO)}:{number}: {line.strip()}"
        for path in code
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if pattern.search(line)
    ]
    assert named == []


def test_every_stack_whose_backend_is_provided_is_a_column():
    columns = Columns(Tracer(Bus())).columns
    expected = {stack for stack in build.stacks() if build.provided(stack)}
    assert set(columns) - {"fake"} == expected
    for stack in expected:
        assert columns[stack].title  # read from the registry or the configuration


def test_every_backend_shape_is_a_dry_run_target():
    shapes = set()
    for stack in build.stacks():
        if build.provided(stack):
            backend = build.static_config(stack)["backend"]  # type: ignore[index]
            shapes.add(backend.get("scheduler") or backend["kind"])
    assert set(dryrun.targets()) == shapes


async def test_a_dry_run_sends_what_it_would_and_reaches_nothing():
    form = {"executable": "/usr/bin/env", "arguments": "true", "copies": 2}
    result = await dryrun.translate(form, launcher=False)
    assert set(result["targets"]) == set(dryrun.targets())
    for name, target in result["targets"].items():
        assert "raised" not in target, (name, target)
        assert any(
            step.get("exchange") or step.get("files") for step in target["steps"]
        ), name
        assert "reaches no resource" not in (target["stopped"] or ""), name


async def test_what_a_backend_cannot_honour_is_refused_before_anything_is_sent():
    form = {"executable": "/usr/bin/env", "container": "docker://almalinux:9"}
    result = await dryrun.translate(form, launcher=False)
    for name, target in result["targets"].items():
        if "raised" in target:
            assert target["raised"] == "SpecificationRejectedError", name


class _Runs:
    """A backend that reaches its resource by running a program."""

    resource = "here"

    async def __aenter__(self) -> _Runs:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def submit(self, spec: object, copies: object = 1) -> str:
        process = await asyncio.create_subprocess_exec(
            "/bin/echo", "hello", stdout=asyncio.subprocess.PIPE
        )
        out, _ = await process.communicate()
        return out.decode()


async def test_a_program_a_backend_runs_is_seen_and_left_alone():
    doors.install()
    tracer = Tracer(Bus())
    traced = traced_backend(_Runs(), "runs", "LIVE", tracer)
    async with traced:
        spec = SubmissionSpec(executable="/bin/echo")
        assert await traced.submit(spec) == "hello\n"  # it ran, as without the demo
    (step,) = tracer.operations[-1].steps
    assert (step["lane"], step["sent"], step["answer"]) == (
        "process",
        "$ /bin/echo hello",
        "exit 0",
    )
    assert step["said"] == "hello\n"


class _AsksInAThread:
    """A backend that makes a blocking HTTP request in a thread, as an XML-RPC client does."""

    resource = "here"

    def __init__(self, url: str) -> None:
        self.url = url

    async def __aenter__(self) -> _AsksInAThread:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def submit(self, spec: object, copies: object = 1) -> str:
        def ask() -> str:
            request = urllib.request.Request(  # noqa: S310  (a local test server)
                self.url, data=b"<call/>", headers={"Content-Type": "text/xml"}
            )
            with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310  (a local test server)
                return response.read().decode()

        return await asyncio.to_thread(ask)


class _Answers(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        body = b"<answer/>"
        self.send_response(200)
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


@pytest.fixture
def server() -> Iterator[str]:
    httpd = HTTPServer(("127.0.0.1", 0), _Answers)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}/rpc"
    finally:
        httpd.shutdown()
        httpd.server_close()


async def test_a_request_made_in_a_thread_is_seen_and_left_alone(server: str):
    bus = Bus()
    browser = bus.listen()  # on this loop: the thread's step must reach it safely
    delivered_on: set[int] = set()
    bus.tap(lambda event: delivered_on.add(threading.get_ident()))
    tracer = Tracer(bus)
    traced = traced_backend(_AsksInAThread(server), "asks", "LIVE", tracer)
    async with traced:
        spec = SubmissionSpec(executable="/bin/echo")
        assert await traced.submit(spec) == "<answer/>"  # read, as without the demo
    (step,) = tracer.operations[-1].steps
    assert (step["lane"], step["sent"], step["answer"]) == (
        "http",
        "POST /rpc",
        "200 OK",
    )
    assert "<answer/>" in step["said"]
    assert [f["text"].strip() for f in step["files"]] == ["<call/>"]
    await asyncio.sleep(0)  # the step was handed to this loop
    seen = []
    while not browser.empty():
        seen.append(browser.get_nowait()["type"])
    assert seen.index("op.step") < seen.index("op.end")
    assert delivered_on == {threading.get_ident()}  # never from the request's thread


async def test_in_a_dry_run_a_request_made_in_a_thread_reaches_nothing():
    tracer = Tracer(Bus())
    # A port nothing listens on: had anything been sent, it would have failed.
    traced = traced_backend(
        _AsksInAThread("http://127.0.0.1:9/rpc"), "asks", "DRY RUN", tracer
    )
    with doors.standing_in():
        async with traced:
            assert await traced.submit(SubmissionSpec(executable="/bin/echo")) == ""
    (step,) = tracer.operations[-1].steps
    assert (step["sent"], step["answer"]) == ("POST /rpc", "200 OK")


async def test_outside_a_contract_call_nothing_is_recorded():
    doors.install()
    process = await asyncio.create_subprocess_exec("/bin/true")
    assert await process.wait() == 0


@pytest.fixture(autouse=True)
def _installed() -> None:
    doors.install()


def test_a_stack_s_fingerprint_changes_when_it_mints_new_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from demo import columns as module

    folder = tmp_path / "credentials" / "stack"
    folder.mkdir(parents=True)
    secret = folder / "secret"
    secret.write_text("first")
    monkeypatch.setattr(
        module.build,
        "static_config",
        lambda stack: {"credentials": {"path": "credentials/stack"}},
    )
    monkeypatch.setattr(module, "compose_file", lambda stack: tmp_path / "compose.yml")
    before = module.minted("any")
    assert before is not None and module.minted("any") == before  # read again: the same
    secret.write_text("second, from a restart")
    assert module.minted("any") != before


async def test_a_stack_restarted_between_two_checks_gets_its_backend_rebuilt(
    monkeypatch: pytest.MonkeyPatch,
):
    from demo import columns as module
    from intercede._backends.fake import FakeBackend

    board = Columns(Tracer(Bus()))
    column = next(c for c in board.columns.values() if c.stack)
    for other in board.columns.values():
        if other is not column:
            other.stack = None  # only this one is checked
    now = {"minted": "at the first start"}
    built: list[str | None] = []

    async def usable(self: Columns, column: object) -> None:
        return None

    async def build_live(
        self: Columns, column: module.Column, exits: object, keep: bool
    ) -> object:
        column.minted = module.minted(column.stack)  # as the real one records it
        built.append(column.minted)
        return traced_backend(FakeBackend(), column.id, "LIVE", self.tracer)

    monkeypatch.setattr(module, "minted", lambda stack: now["minted"])
    monkeypatch.setattr(Columns, "_problem", usable)
    monkeypatch.setattr(Columns, "_build_live", build_live)
    await board.refresh()
    await board.refresh()  # nothing changed: the backend is kept
    assert built == ["at the first start"]
    now["minted"] = "after a restart"  # faster than a check could see it down
    await board.refresh()
    assert built == ["at the first start", "after a restart"]
    assert column.state == "online"
    await board.close()
