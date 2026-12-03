"""The Presentation page: the demo site (``pixi run demo``) inside the app.

The site is the checkout's own ``demo/`` app, run by the checkout's ``demo``
environment, exactly as ``pixi run demo`` runs it: the app starts it the first time
the page is opened, and stops it when the app closes. A server already answering on
the port (one started by hand) is used as it is, and left running.

The site's *Classes* link opens the diagram here instead of the web page, a link to
another site opens in the browser, and the app's theme is the site's.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QCoreApplication,
    QObject,
    QProcess,
    QProcessEnvironment,
    QSettings,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .style import is_dark, mono
from .widgets import tool
from .work import branch

HOST = "127.0.0.1"
PORT = 8470  # the port ``pixi run demo`` uses
STARTUP_S = 120  # building every stack's backend takes a while the first time
_LOG_LINES = 4000


# Run before the server, in its own process: the kernel ends it when the app ends,
# also when the app crashes, so no server is left behind that nothing will stop.
# (Linux's PR_SET_PDEATHSIG; argv[1] is the app's pid, in case it already went.)
_WITH_THE_APP = """\
import ctypes, os, signal, sys
ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)
if os.getppid() != int(sys.argv[1]):
    sys.exit(0)
os.execv(sys.executable, [sys.executable, *sys.argv[2:]])
"""


def demo_python(repo: Path) -> Path:
    return repo / ".pixi" / "envs" / "demo" / "bin" / "python"


def _pixi() -> str | None:
    found = shutil.which("pixi") or str(Path.home() / ".pixi" / "bin" / "pixi")
    return found if os.access(found, os.X_OK) else None


class Server(QObject):
    """The demo's server: found running, or started and watched until it answers."""

    # absent, missing, installing, starting, running, external, failed, stopped
    changed = Signal(str, str)
    output = Signal(str)

    def __init__(self, repo: Path) -> None:
        super().__init__()
        self.repo = repo
        self.state = "stopped"
        self.process: QProcess | None = None
        self.installer: QProcess | None = None
        self.network = QNetworkAccessManager(self)
        self.poll = QTimer(self)
        self.poll.setInterval(400)
        self.poll.timeout.connect(self._probe)
        self.waited = 0.0
        self.tail: list[str] = []
        self.closed = False  # the app is closing: nothing starts any more

    @property
    def url(self) -> str:
        return f"http://{HOST}:{PORT}"

    def _set(self, state: str, text: str = "") -> None:
        self.state = state
        self.changed.emit(state, text)

    def start(self) -> None:
        """Use the server that answers, or start one."""
        if self.closed or self.state in (
            "starting",
            "running",
            "external",
            "installing",
        ):
            return
        if not (self.repo / "demo" / "__main__.py").exists():
            self._set(
                "absent",
                f"This checkout is on {branch(self.repo) or 'a branch'} without demo/: "
                "the presentation lives on the demo branch.",
            )
            return
        self._ask(lambda ok: self._set("external") if ok else self._launch())

    def _ask(self, then: Any) -> None:
        """Whether the demo answers on the port, without waiting for it."""
        request = QNetworkRequest(QUrl(f"{self.url}/api/meta"))
        request.setTransferTimeout(1500)
        reply = self.network.get(request)

        def done() -> None:
            ok = reply.error() == QNetworkReply.NetworkError.NoError
            if ok:
                try:
                    ok = isinstance(json.loads(bytes(reply.readAll().data())), dict)
                except ValueError:
                    ok = False
            reply.deleteLater()
            then(ok)

        reply.finished.connect(done)

    def _launch(self) -> None:
        if self.closed:  # the answer came after the app began to close
            return
        python = demo_python(self.repo)
        if not python.exists():
            self._set(
                "missing",
                "The checkout has no demo environment yet. Install it once: "
                "pixi install -e demo",
            )
            return
        self.tail = []
        process = QProcess(self)
        process.setProgram(str(python))
        arguments = ["-m", "demo", "--host", HOST, "--port", str(PORT)]
        if sys.platform.startswith("linux"):
            pid = str(QCoreApplication.applicationPid())
            arguments = ["-c", _WITH_THE_APP, pid, *arguments]
        process.setArguments(arguments)
        process.setWorkingDirectory(str(self.repo))
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("PATH", f"{python.parent}{os.pathsep}{env.value('PATH')}")
        process.setProcessEnvironment(env)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(lambda: self._read(process))
        process.finished.connect(lambda code, _status: self._ended(process, code))
        self.process = process
        self.output.emit(f"$ {python.name} -m demo --port {PORT}   (in {self.repo})\n")
        process.start()
        self.waited = 0.0
        self._set("starting", "Starting the demo server…")
        self.poll.start()

    def _read(self, process: QProcess) -> None:
        text = bytes(process.readAllStandardOutput().data()).decode(errors="replace")
        self.tail = (self.tail + text.splitlines())[-40:]
        self.output.emit(text)

    def _probe(self) -> None:
        self.waited += self.poll.interval() / 1000
        if self.waited > STARTUP_S:
            self.poll.stop()
            self._set("failed", f"The server did not answer within {STARTUP_S} s.")
            return

        def answered(ok: bool) -> None:
            if ok and self.state == "starting":
                self.poll.stop()
                self._set("running")

        self._ask(answered)

    def _ended(self, process: QProcess, code: int) -> None:
        if process is not self.process:
            return
        self.poll.stop()
        self.process = None
        if self.state == "stopping":
            self._set("stopped")
            return
        last = "\n".join(self.tail[-12:])
        self._set("failed", f"The server stopped (exit {code}).\n\n{last}")

    def install(self) -> None:
        """``pixi install -e demo``, then start."""
        pixi = _pixi()
        if pixi is None:
            self._set("missing", "pixi was not found: https://pixi.sh installs it.")
            return
        installer = QProcess(self)
        installer.setProgram(pixi)
        installer.setArguments(["install", "-e", "demo"])
        installer.setWorkingDirectory(str(self.repo))
        installer.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        installer.readyReadStandardOutput.connect(
            lambda: self.output.emit(
                bytes(installer.readAllStandardOutput().data()).decode(errors="replace")
            )
        )

        def done(code: int, _status: Any) -> None:
            self.installer = None
            if code == 0:
                self.state = "stopped"
                self.start()
            else:
                self._set("missing", f"pixi install -e demo failed (exit {code}).")

        installer.finished.connect(done)
        self.installer = installer
        self.output.emit("$ pixi install -e demo\n")
        installer.start()
        self._set(
            "installing", "Installing the demo environment (pixi install -e demo)…"
        )

    def restart(self) -> None:
        if self.state == "external":
            return
        self.stop()
        self.state = "stopped"
        self.start()

    def stop(self) -> None:
        """Stop the server this app started; one started by hand is left running."""
        self.poll.stop()
        process, self.process = self.process, None
        if process is not None and process.state() != QProcess.ProcessState.NotRunning:
            self.state = "stopping"
            process.finished.disconnect()
            process.readyReadStandardOutput.disconnect()
            process.terminate()
            if not process.waitForFinished(4000):
                process.kill()
                process.waitForFinished(1000)
            self.state = "stopped"
        if self.installer is not None:
            self.installer.finished.disconnect()
            self.installer.kill()
            self.installer.waitForFinished(1000)
            self.installer = None


class PresentPage(QWidget):
    """The demo site, with the server's state above it and its log below."""

    open_class = Signal(str)  # a class name, or "" for the whole diagram
    full_screen = Signal()

    def __init__(self, repo: Path) -> None:
        super().__init__()
        self.repo = repo
        self.stored = QSettings()
        self.colours: dict[str, str] = {}
        self.web: Any = None
        self.server = Server(repo)
        self.server.changed.connect(self.changed)
        self.server.output.connect(self.log_text)
        self.stale = False

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._bar())
        self.split = QSplitter(Qt.Orientation.Vertical)
        self.split.setHandleWidth(1)
        self.body = QStackedWidget()
        self.body.addWidget(self._message())
        self.split.addWidget(self.body)
        self.log = QPlainTextEdit()
        self.log.setObjectName("code")
        self.log.setReadOnly(True)
        self.log.setFont(mono(12))
        self.log.setMaximumBlockCount(_LOG_LINES)
        self.log.hide()
        self.split.addWidget(self.log)
        self.split.setStretchFactor(0, 1)
        column.addWidget(self.split, 1)

        for key, act in [
            ("F5", self.reload),
            ("Ctrl+=", lambda: self.zoom(1.1)),
            ("Ctrl++", lambda: self.zoom(1.1)),
            ("Ctrl+-", lambda: self.zoom(1 / 1.1)),
            ("Ctrl+0", lambda: self.zoom(0)),
        ]:
            shortcut = QShortcut(QKeySequence(key), self, act)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)

    def _bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("bar")
        self.bar = bar
        row = QHBoxLayout(bar)
        row.setContentsMargins(14, 6, 10, 6)
        row.setSpacing(4)
        self.dot = QLabel("●")
        row.addWidget(self.dot)
        row.addSpacing(4)
        self.status = QLabel("Not started")
        self.status.setObjectName("muted")
        row.addWidget(self.status, 1)
        self.restart_button = QPushButton("Restart server")
        self.restart_button.setProperty("icon_name", "refresh")
        self.restart_button.setToolTip(
            "Stop the demo server and start it again, with the code as it is now"
        )
        self.restart_button.clicked.connect(lambda _checked=False: self.restart())
        row.addWidget(self.restart_button)
        row.addSpacing(6)
        row.addWidget(tool("refresh", "Reload the page (F5)", self.reload))
        self.log_button = tool("code", "The server's output", self.toggle_log)
        self.log_button.setCheckable(True)
        row.addWidget(self.log_button)
        row.addWidget(
            tool(
                "open", "Open in the browser", lambda: self._browser(self.current_url())
            )
        )
        row.addWidget(
            tool("fit", "Full screen, for presenting (F11)", self.full_screen.emit)
        )
        return bar

    def _message(self) -> QWidget:
        panel = QWidget()
        column = QVBoxLayout(panel)
        column.setContentsMargins(40, 40, 40, 40)
        column.addStretch(1)
        self.headline = QLabel("The presentation")
        self.headline.setObjectName("title")
        self.headline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.addWidget(self.headline)
        self.explain = QLabel()
        self.explain.setObjectName("muted")
        self.explain.setWordWrap(True)
        self.explain.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.explain.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.explain.setMaximumWidth(760)
        column.addWidget(self.explain, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addSpacing(14)
        self.action = QPushButton()
        self.action.setObjectName("primary")
        self.action.setMinimumHeight(36)
        self.action.clicked.connect(lambda _checked=False: self._act())
        self.action.hide()
        column.addWidget(self.action, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addStretch(2)
        return panel

    # -- the server ------------------------------------------------------------------------

    def start(self) -> None:
        """Shown: start the server the first time."""
        if self.server.state in ("stopped", "absent"):
            self.server.start()

    def restart(self) -> None:
        self.stale = False
        self.server.restart()

    def code_changed(self) -> None:
        """The code or the branch changed: a server this app started runs the old code."""
        if self.server.state == "running":
            self.stale = True
            self.update_bar()
        elif self.server.state == "absent":
            self.server.state = "stopped"
            if self.isVisible():
                self.server.start()

    def changed(self, state: str, text: str) -> None:
        """The server's state changed: show the site, or say why it is not there."""
        self.update_bar()
        if state in ("running", "external"):
            self.show_site()
            return
        self.headline.setText(
            {
                "starting": "Starting the presentation…",
                "installing": "Installing the demo environment…",
                "missing": "The demo environment is missing",
                "absent": "No presentation on this branch",
            }.get(state, "The presentation is not running")
        )
        self.explain.setText(text)
        label = {
            "missing": "Install it (pixi install -e demo)",
            "failed": "Start it again",
        }.get(state)
        self.action.setVisible(label is not None)
        if label:
            self.action.setText(label)
        if state == "failed" and not self.log.isVisible():
            self.toggle_log()
        self.body.setCurrentIndex(0)

    def update_bar(self) -> None:
        state = self.server.state
        c = self.colours or {"ink-3": "#888", "done": "#1a8f4c", "failed": "#d0312d"}
        colour = {
            "running": c["done"],
            "external": c["done"],
            "failed": c["failed"],
            "missing": c["failed"],
            "starting": c.get("waiting", "#c98a00"),
            "installing": c.get("waiting", "#c98a00"),
        }.get(state, c["ink-3"])
        self.dot.setStyleSheet(f"color: {colour}")
        where = f"{HOST}:{PORT}"
        status = {
            "running": f"Running on {where}, started by this app",
            "external": f"Using the demo server already running on {where}",
            "starting": "Starting the demo server…",
            "installing": "Installing the demo environment…",
            "failed": "The demo server is not running",
            "missing": "The demo environment is missing",
            "absent": "No demo in this checkout",
            "stopped": "Stopped",
        }.get(state, state)
        if self.stale and state == "running":
            status += " · the code changed: restart it to show the new code"
        self.status.setText(status)
        self.restart_button.setEnabled(state in ("running", "failed"))
        self.restart_button.setToolTip(
            "A server started by hand is stopped where it was started"
            if state == "external"
            else "Stop the demo server and start it again, with the code as it is now"
        )

    def _act(self) -> None:
        if self.server.state == "missing":
            self.server.install()
        else:
            self.restart()

    def log_text(self, text: str) -> None:
        self.log.moveCursor(self.log.textCursor().MoveOperation.End)
        self.log.insertPlainText(text)
        self.log.ensureCursorVisible()

    def toggle_log(self) -> None:
        self.log.setVisible(not self.log.isVisible())
        self.log_button.setChecked(self.log.isVisible())
        if self.log.isVisible():
            self.split.setSizes([max(200, self.height() - 260), 220])

    # -- the site --------------------------------------------------------------------------

    def theme(self) -> str:
        return "dark" if self.colours and is_dark(self.colours) else "light"

    def show_site(self) -> None:
        if self.web is None:
            from . import web  # Qt WebEngine: only now

            self.web = web.view(self.decide, self)
            self.web.setZoomFactor(float(self.stored.value("present/zoom", 1.0)))
            self.web.loadFinished.connect(lambda _ok: self._sync_theme())
            self.body.addWidget(self.web)
        if self.web.url().isEmpty() or self.web.url().port() != PORT:
            self.web.setUrl(QUrl(f"{self.server.url}/?theme={self.theme()}#job-board"))
        else:
            self.web.reload()
        self.body.setCurrentWidget(self.web)
        self.web.setFocus()

    def reload(self) -> None:
        if self.web is not None and self.server.state in ("running", "external"):
            self.web.reload()
        elif self.server.state in ("failed", "stopped"):
            self.restart()

    def current_url(self) -> QUrl:
        if self.web is not None and not self.web.url().isEmpty():
            return self.web.url()
        return QUrl(self.server.url)

    def zoom(self, factor: float) -> None:
        if self.web is None:
            return
        value = (
            1.0 if factor == 0 else max(0.3, min(3.0, self.web.zoomFactor() * factor))
        )
        self.web.setZoomFactor(value)
        self.stored.setValue("present/zoom", value)

    def set_colours(self, colours: dict[str, str]) -> None:
        self.colours = colours
        self.update_bar()
        self._sync_theme()

    def _sync_theme(self) -> None:
        if self.web is None:
            return
        theme = self.theme()
        self.web.page().runJavaScript(
            f"document.documentElement.dataset.theme = '{theme}';"
            f"try {{ localStorage.setItem('theme', '{theme}'); }} catch (e) {{}}"
        )

    def decide(self, url: QUrl, clicked: bool) -> Callable[[], None] | None:
        """The site's own pages stay here; its class diagram is the app's; the rest is the browser's."""
        ours = url.host() in (HOST, "localhost") and url.port() == PORT
        if ours and url.path() == "/classes":
            name = QUrl.fromPercentEncoding(url.fragment().encode())
            return lambda: self.open_class.emit(name)
        if ours or url.scheme() in ("data", "about", "blob"):
            return None
        if clicked or url.scheme() in ("http", "https"):
            return lambda: self._browser(url)
        return lambda: None

    def _browser(self, url: QUrl) -> None:
        QDesktopServices.openUrl(url)

    def stop(self) -> None:
        """The app is closing: stop the server it started, and start nothing more."""
        self.server.closed = True
        self.server.stop()
