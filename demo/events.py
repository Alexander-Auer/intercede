"""The event bus every view is drawn from, and the redaction applied before anything leaves it.

Every event the browser sees, live or replayed, passes through ``Bus.publish``.
Redaction happens there, once, so neither a view nor a recording can ever hold
a secret that the tracing layer registered.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

REDACTED = "‹redacted›"
# Secrets shorter than this are not searched for: replacing every "a" in a trace
# would hide everything and protect nothing.
MIN_SECRET = 6
# A run of base64 (lines of it, as a heredoc holds it) long enough to hide a
# secret; spaces end a run, so ordinary text is never taken for one.
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/][A-Za-z0-9+/=\r\n]{38,}[A-Za-z0-9+/=]")
# How deep encodings inside encodings are opened: a file in a script in a template.
_NESTING = 3


class Redactor:
    """Replaces every registered secret, and the home directory, in any value."""

    def __init__(self) -> None:
        self._secrets: set[str] = set()
        self._home = str(Path.home())

    def add(self, secret: str | bytes) -> None:
        """Register a secret, in its own form and in the forms it may be shown in."""
        raw = secret if isinstance(secret, bytes) else secret.encode()
        forms = {raw.decode(errors="replace"), base64.b64encode(raw).decode()}
        # A PEM key: also each of its lines, should a tool print part of it.
        for line in raw.decode(errors="replace").splitlines():
            if not line.startswith("-----"):
                forms.add(line.strip())
        self._secrets |= {form for form in forms if len(form) >= MIN_SECRET}

    def scrub(self, value: Any) -> Any:
        """Return ``value`` with every secret replaced; containers are copied."""
        if isinstance(value, str):
            for secret in sorted(self._secrets, key=len, reverse=True):
                if secret in value:
                    value = value.replace(secret, REDACTED)
            # A secret base64-encoded inside something itself encoded (a file in
            # a script a VM is given) shows in none of its registered forms.
            value = _BASE64_RUN.sub(
                lambda run: (
                    REDACTED if self._hidden_in(run.group(), 1) else run.group()
                ),
                value,
            )
            if self._home and self._home != "/":
                value = value.replace(self._home, "~")
            return value
        if isinstance(value, dict):
            return {self.scrub(k): self.scrub(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.scrub(item) for item in value]
        return value

    def _hidden_in(self, run: str, depth: int) -> bool:
        """Tell whether a base64 run decodes to a secret, at any depth up to ``_NESTING``."""
        joined = re.sub(r"[\r\n]", "", run)
        text = _decoded(joined)
        if text is None:
            # A text cut short (a long body, as shown) may end a run mid-block:
            # its whole blocks still decode, and may still hold the secret.
            whole = joined.rstrip("=")
            text = _decoded(whole[: len(whole) - len(whole) % 4])
        if text is None:  # not base64 after all
            return False
        if any(secret in text for secret in self._secrets):
            return True
        return depth < _NESTING and any(
            self._hidden_in(inner.group(), depth + 1)
            for inner in _BASE64_RUN.finditer(text)
        )


class Bus:
    """Fans events out to every open browser, and to the recording when one runs."""

    def __init__(self) -> None:
        self.redactor = Redactor()
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._taps: list[Callable[[dict[str, Any]], None]] = []
        # False while a recording plays: live events then reach no browser.
        self.live = True
        # The loop the browsers listen on: an event published from another
        # thread (a backend's blocking call) is handed to it.
        self._loop: asyncio.AbstractEventLoop | None = None

    def publish(self, event: dict[str, Any], *, replayed: bool = False) -> None:
        """Redact ``event`` and send it to every subscriber and tap.

        A replayed event reaches the browsers only; a live one reaches them
        only while no recording plays, and the taps (the recorder) always.
        """
        clean = self.redactor.scrub(event)
        clean.setdefault("t", time.time())
        if self._loop is not None and not _running_on(self._loop):
            with contextlib.suppress(RuntimeError):  # the loop has closed
                self._loop.call_soon_threadsafe(self._deliver, clean, replayed)
            return
        self._deliver(clean, replayed)

    def _deliver(self, clean: dict[str, Any], replayed: bool) -> None:
        if self.live or replayed:
            for queue in self._subscribers:
                queue.put_nowait(clean)
        if not replayed:
            for tap in self._taps:
                tap(clean)

    def tap(self, callback: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Call ``callback`` with every redacted event; return what removes it."""
        self._taps.append(callback)
        return lambda: self._taps.remove(callback)

    def listen(self) -> asyncio.Queue[dict[str, Any]]:
        """Return a queue that receives every event published from now on."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._loop = asyncio.get_running_loop()
        self._subscribers.add(queue)
        return queue

    def unlisten(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)


def _decoded(run: str) -> str | None:
    try:
        return base64.b64decode(run, validate=True).decode(errors="replace")
    except ValueError:
        return None


def _running_on(loop: asyncio.AbstractEventLoop) -> bool:
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:  # no loop runs in this thread
        return False
