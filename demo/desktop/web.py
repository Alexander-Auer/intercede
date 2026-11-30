"""A web view whose links the app decides about: the Presentation and Docs pages use it.

Qt WebEngine is imported only here, and only when a page that needs it is first
opened, so the diagram opens as quickly as before.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWebEngineCore import (
    QWebEngineDownloadRequest,
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineSettings,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QFileDialog, QWidget

# What the app does with a link instead of the view: run once Qt has finished asking.
Action = Callable[[], None]
# Given where a link goes and whether it was clicked: None lets the view go there,
# an action keeps the view where it is and does that instead. It only decides:
# showing another page while Qt asks about this one crashes Qt WebEngine.
Decide = Callable[[QUrl, bool], Action | None]


def _later(action: Action) -> None:
    QTimer.singleShot(0, action)


class LinkPage(QWebEnginePage):
    """A page that asks ``decide`` before following a link, also one to a new window."""

    def __init__(self, decide: Decide, parent: QWidget) -> None:
        super().__init__(QWebEngineProfile.defaultProfile(), parent)
        self.decide = decide
        self._popups: list[QWebEnginePage] = []

    def acceptNavigationRequest(  # noqa: N802 (Qt's name)
        self, url: QUrl | str, kind: QWebEnginePage.NavigationType, main_frame: bool
    ) -> bool:
        if not main_frame:
            return True
        clicked = kind == QWebEnginePage.NavigationType.NavigationTypeLinkClicked
        action = self.decide(QUrl(url), clicked)
        if action is None:
            return True
        _later(action)
        return False

    def createWindow(  # noqa: N802 (Qt's name)
        self, _kind: QWebEnginePage.WebWindowType
    ) -> QWebEnginePage:
        """A link to a new window (``target=_blank``): decided like any other link."""
        popup = _Popup(self)
        self._popups.append(popup)
        return popup


class _Popup(QWebEnginePage):
    """Never shown: it hands the address it is sent to to its opener, then goes."""

    def __init__(self, opener: LinkPage) -> None:
        super().__init__(opener.profile(), opener)
        self.opener = opener

    def acceptNavigationRequest(  # noqa: N802 (Qt's name)
        self, url: QUrl | str, _kind: QWebEnginePage.NavigationType, _main: bool
    ) -> bool:
        address = QUrl(url)
        action = self.opener.decide(address, True)
        _later(action or (lambda: self.opener.setUrl(address)))  # its own site: here
        if self in self.opener._popups:
            self.opener._popups.remove(self)
        self.deleteLater()
        return False


def view(decide: Decide, parent: QWidget) -> QWebEngineView:
    """A web view with a ``LinkPage``, local files allowed, downloads saved where asked."""
    web = QWebEngineView(parent)
    page = LinkPage(decide, web)
    web.setPage(page)
    settings = page.settings()
    settings.setAttribute(
        QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True
    )
    settings.setAttribute(
        QWebEngineSettings.WebAttribute.FocusOnNavigationEnabled, True
    )
    profile = page.profile()
    if not profile.property("intercede_downloads"):
        profile.setProperty("intercede_downloads", True)
        profile.downloadRequested.connect(lambda item: _download(item, parent))
    return web


def _download(item: QWebEngineDownloadRequest, parent: QWidget) -> None:
    target, _ = QFileDialog.getSaveFileName(
        parent,
        "Save",
        str(Path.home() / item.downloadFileName()),
    )
    if not target:
        item.cancel()
        return
    item.setDownloadDirectory(str(Path(target).parent))
    item.setDownloadFileName(Path(target).name)
    item.accept()


def external(url: QUrl) -> None:
    """Open an address that is not the app's in the system's browser."""
    QDesktopServices.openUrl(url)
