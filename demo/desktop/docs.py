"""The Docs page: the checkout's Markdown, read like a documentation site.

The pages on the left in the order the docs give them, the page in the middle, and
what is on it on the right, following as you read. Search finds a page by any of its
words. A link to another page opens it here, one to a file of the repository opens
the file in the editor, and a class name in backticks shows the class in the diagram.
A page is shown again as soon as its file is saved, so it also previews an edit.
"""

from __future__ import annotations

import html
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QFileSystemWatcher,
    QMargins,
    QSettings,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import docsite as ds
from .style import caps, icon, is_dark, mono, sans
from .widgets import tool
from .work import branch

PATH_ROLE = Qt.ItemDataRole.UserRole


def _section(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("section")
    label.setFont(caps(10.5))
    return label


class DocsPage(QWidget):
    """The docs: a tree and a search, the page, and its table of contents."""

    open_class = Signal(str)  # a class name
    open_file = Signal(str, int)  # a path in the checkout, a line

    def __init__(self, repo: Path) -> None:
        super().__init__()
        self.repo = repo
        self.stored = QSettings()
        self.docs: list[ds.Doc] = []
        self.by_path: dict[str, ds.Doc] = {}
        self.model: dict[str, Any] | None = None
        self.names: set[str] = set()
        self.colours: dict[str, str] = {}
        self.current = ""
        self.rendered: ds.Rendered | None = None
        self.history: list[tuple[str, str]] = []
        self.place = -1
        self.find_next = ""
        self.web: Any = None  # the QWebEngineView, made when the page is first shown
        self.toc_items: dict[str, QListWidgetItem] = {}

        splitter = QSplitter()
        splitter.setHandleWidth(1)
        splitter.addWidget(self._side())
        splitter.addWidget(self._centre())
        splitter.addWidget(self._contents())
        splitter.setStretchFactor(1, 1)
        splitter.setCollapsible(1, False)
        splitter.setSizes([300, 900, 250])
        self.splitter = splitter
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(splitter)

        for keys, act in [
            (["Ctrl+F", "Ctrl+K"], self.focus_search),
            (["Alt+Left", "Back"], self.back),
            (["Alt+Right", "Forward"], self.forward),
            (["Ctrl+E"], self.edit),
        ]:
            for key in keys:
                shortcut = QShortcut(QKeySequence(key), self, act)
                shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)

        self.watcher = QFileSystemWatcher(self)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(250)
        self.debounce.timeout.connect(self.refresh)
        self.watcher.fileChanged.connect(lambda _: self.debounce.start())
        self.watcher.directoryChanged.connect(lambda _: self.debounce.start())
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(120)
        self.search_timer.timeout.connect(self.run_search)
        self.read()

    # -- building ----------------------------------------------------------------------

    def _side(self) -> QWidget:
        side = QWidget()
        side.setObjectName("side")
        column = QVBoxLayout(side)
        column.setContentsMargins(18, 18, 12, 10)
        column.setSpacing(6)
        title = QLabel("Docs")
        title.setObjectName("apptitle")
        column.addWidget(title)
        self.caption = QLabel()
        self.caption.setObjectName("subtitle")
        self.caption.setWordWrap(True)
        column.addWidget(self.caption)
        column.addSpacing(8)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search the docs…  (Ctrl+F)")
        self.search.setClearButtonEnabled(True)
        self.search_icon = QAction(self.search)
        self.search.addAction(
            self.search_icon, QLineEdit.ActionPosition.LeadingPosition
        )
        self.search.textChanged.connect(lambda _: self.search_timer.start())
        self.search.returnPressed.connect(self.open_first_hit)
        column.addWidget(self.search)
        column.addSpacing(4)

        self.lists = QStackedWidget()
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        self.tree.setFont(sans(13.5))
        self.tree.itemClicked.connect(self._tree_clicked)
        self.tree.itemActivated.connect(self._tree_clicked)
        self.lists.addWidget(self.tree)
        self.hits = QListWidget()
        self.hits.setObjectName("hits")
        self.hits.setWordWrap(True)
        self.hits.itemClicked.connect(self._hit_clicked)
        self.hits.itemActivated.connect(self._hit_clicked)
        self.lists.addWidget(self.hits)
        column.addWidget(self.lists, 1)
        return side

    def _centre(self) -> QWidget:
        centre = QWidget()
        column = QVBoxLayout(centre)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        bar = QFrame()
        bar.setObjectName("bar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(4)
        self.back_button = tool("back", "Back (Alt+←)", self.back)
        self.forward_button = tool("step", "Forward (Alt+→)", self.forward)
        row.addWidget(self.back_button)
        row.addWidget(self.forward_button)
        row.addSpacing(6)
        self.crumbs = QLabel()
        self.crumbs.setObjectName("crumbs")
        self.crumbs.setFont(mono(12))
        self.crumbs.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        row.addWidget(self.crumbs, 1)
        self.edit_button = tool(
            "open", "Open this page in the editor (Ctrl+E)", self.edit
        )
        row.addWidget(self.edit_button)
        column.addWidget(bar)
        self.body = QStackedWidget()
        self.waiting = QLabel("Opening the docs…")
        self.waiting.setObjectName("muted")
        self.waiting.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.addWidget(self.waiting)
        column.addWidget(self.body, 1)
        return centre

    def _contents(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("detail")
        column = QVBoxLayout(panel)
        column.setContentsMargins(14, 18, 14, 14)
        column.setSpacing(4)
        column.addWidget(_section("On this page"))
        self.toc = QListWidget()
        self.toc.setObjectName("toc")
        self.toc.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.toc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.toc.itemClicked.connect(self._toc_clicked)
        column.addWidget(self.toc, 1)
        self.toc_panel = panel
        return panel

    # -- the pages ---------------------------------------------------------------------

    def read(self) -> None:
        """Read every page again, and watch their files and folders."""
        self.docs = ds.collect(self.repo)
        self.by_path = {doc.path: doc for doc in self.docs}
        where = branch(self.repo)
        self.caption.setText(
            f"{len(self.docs)} pages, from {where}"
            if where
            else f"{len(self.docs)} pages"
        )
        self.fill_tree()
        files = [str(self.repo / doc.path) for doc in self.docs]
        folders = sorted({str(Path(f).parent) for f in files})
        docs = self.repo / ds.DOCS
        if docs.is_dir():
            folders += [str(p) for p in docs.rglob("*") if p.is_dir()]
        watched = set(self.watcher.files()) | set(self.watcher.directories())
        new = [p for p in [*files, *folders] if p not in watched]
        if new:
            self.watcher.addPaths(new)

    def refresh(self) -> None:
        """A file changed, or the branch did: read again, and show the page again if it changed."""
        old = self.by_path.get(self.current)
        self.read()
        new = self.by_path.get(self.current)
        if self.web is None:
            return
        if new is None:
            if home := self.home():
                self.open_doc(home, record=False)
            return
        if old is None or old.text != new.text:
            self.show_current(keep_scroll=True)

    def fill_tree(self) -> None:
        self.tree.clear()

        def add(node: ds.Node, parent: QTreeWidgetItem | None) -> None:
            item = QTreeWidgetItem([node.title])
            item.setData(0, PATH_ROLE, node.path)
            item.setToolTip(0, node.path or node.title)
            if node.path is None:
                item.setFont(0, caps(10.5))
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            if parent is None:
                self.tree.addTopLevelItem(item)
            else:
                parent.addChild(item)
            for child in node.children:
                add(child, item)

        for root in ds.outline(self.docs):
            add(root, None)
        self.tree.expandToDepth(1)
        self.mark_in_tree()

    def mark_in_tree(self) -> None:
        def walk(item: QTreeWidgetItem) -> bool:
            if item.data(0, PATH_ROLE) == self.current:
                self.tree.setCurrentItem(item)
                return True
            return any(walk(item.child(i)) for i in range(item.childCount()))

        for i in range(self.tree.topLevelItemCount()):
            if walk(self.tree.topLevelItem(i)):
                break

    def start(self, model: dict[str, Any] | None) -> None:
        """Shown: make the web view the first time, and open the last page read."""
        self.set_model(model)
        if self.web is not None:
            return
        from . import web  # Qt WebEngine: only now

        self.web = web.view(self.decide, self)
        self.web.titleChanged.connect(self._reading)
        self.web.loadFinished.connect(self._loaded)
        self.body.addWidget(self.web)
        self.body.setCurrentWidget(self.web)
        last = str(self.stored.value("docs/page", ""))
        if last not in self.by_path:
            last = self.home()
        if last:
            self.open_doc(last)
        else:
            self.waiting.setText("This checkout has no Markdown to show.")
            self.body.setCurrentWidget(self.waiting)

    def home(self) -> str:
        """The page to show when there is no other: the docs' index, else the first."""
        if f"{ds.DOCS}/index.md" in self.by_path:
            return f"{ds.DOCS}/index.md"
        return self.docs[0].path if self.docs else ""

    def set_model(self, model: dict[str, Any] | None) -> None:
        """The classes read from the code: for the links to them and the API pages."""
        if model is None or model is self.model:
            return
        self.model = model
        self.names = {c["name"] for c in model.get("classes", [])}
        if self.web is not None and self.current:
            self.show_current(keep_scroll=True)

    def set_colours(self, colours: dict[str, str]) -> None:
        self.colours = colours
        self.search_icon.setIcon(icon("search", colours["ink-3"]))
        if self.web is not None and self.current:
            self.show_current(keep_scroll=True)

    def open_doc(
        self, path: str, anchor: str = "", *, find: str = "", record: bool = True
    ) -> None:
        if path not in self.by_path:
            return
        if record:
            del self.history[self.place + 1 :]
            self.history.append((path, anchor))
            self.place = len(self.history) - 1
        self.current = path
        self.stored.setValue("docs/page", path)
        self.find_next = find
        self.show_current(anchor=anchor)
        self.mark_in_tree()
        self.update_bar()

    def show_current(self, *, anchor: str = "", keep_scroll: bool = False) -> None:
        if self.web is None or not self.colours:
            return
        doc = self.by_path[self.current]
        self.rendered = ds.render(
            doc.text,
            names=self.names,
            api=lambda module: ds.api_html(module, self.model),
        )
        scroll = self.web.page().scrollPosition().y() if keep_scroll else 0.0
        text = ds.page(
            self.rendered,
            self.colours,
            dark=is_dark(self.colours),
            sans=sans(15).family(),
            mono=mono(13).family(),
            anchor=anchor,
            scroll=scroll,
        )
        self.web.setHtml(text, QUrl.fromLocalFile(str(self.repo / doc.path)))
        self.fill_toc()

    def fill_toc(self) -> None:
        self.toc.clear()
        self.toc_items = {}
        if self.rendered is None:
            return
        top = min((level for level, _, _ in self.rendered.toc), default=1)
        for level, anchor, text in self.rendered.toc:
            if level > top + 2:
                continue
            item = QListWidgetItem(("    " * (level - top)) + text)
            item.setData(PATH_ROLE, anchor)
            item.setToolTip(text)
            if level == top:
                font = sans(13, sans(13).Weight.DemiBold)
                item.setFont(font)
            self.toc.addItem(item)
            self.toc_items[anchor] = item

    def update_bar(self) -> None:
        self.back_button.setEnabled(self.place > 0)
        self.forward_button.setEnabled(self.place < len(self.history) - 1)
        parts = self.current.split("/")
        self.crumbs.setText(" › ".join(parts))
        self.crumbs.setToolTip(str(self.repo / self.current))

    # -- following links ---------------------------------------------------------------

    def decide(self, url: QUrl, clicked: bool) -> Callable[[], None] | None:
        """The page being shown loads; a clicked link is the app's to follow."""
        if not clicked:
            return None
        return lambda: self.follow(url)

    def follow(self, url: QUrl) -> None:
        """Where a link goes: a page here, a class in the diagram, a file, or the browser."""
        query = dict(
            part.split("=", 1) for part in url.query().split("&") if "=" in part
        )
        if "class" in query:
            self.open_class.emit(QUrl.fromPercentEncoding(query["class"].encode()))
            return
        if url.scheme() in ("http", "https", "mailto"):
            from .web import external

            external(url)
            return
        if not url.isLocalFile():
            return
        target = Path(url.toLocalFile())
        try:
            rel = target.resolve().relative_to(self.repo.resolve()).as_posix()
        except ValueError:
            return
        anchor = url.fragment()
        if rel == self.current:
            if anchor:
                self.scroll_to(anchor)
            return
        if target.is_dir():
            for name in ("index.md", "README.md"):
                if f"{rel}/{name}" in self.by_path:
                    self.open_doc(f"{rel}/{name}", anchor)
                    return
        if rel in self.by_path:
            self.open_doc(rel, anchor)
        elif target.exists():
            self.open_file.emit(rel, 1)

    def scroll_to(self, anchor: str) -> None:
        if self.web is not None:
            self.web.page().runJavaScript(
                f"document.getElementById({ds._js(anchor)})?.scrollIntoView()"
            )

    def back(self) -> None:
        if self.place > 0:
            self.place -= 1
            self.open_doc(*self.history[self.place], record=False)

    def forward(self) -> None:
        if self.place < len(self.history) - 1:
            self.place += 1
            self.open_doc(*self.history[self.place], record=False)

    def edit(self) -> None:
        if self.current:
            self.open_file.emit(self.current, 1)

    def _reading(self, title: str) -> None:
        """The page says which heading is being read (``at:<anchor>``)."""
        if not title.startswith("at:"):
            return
        item = self.toc_items.get(title[3:])
        if item is not None:
            self.toc.setCurrentItem(item)
            self.toc.scrollToItem(item)

    def _loaded(self, ok: bool) -> None:
        if ok and self.find_next and self.web is not None:
            self.web.page().findText(self.find_next)

    def _tree_clicked(self, item: QTreeWidgetItem) -> None:
        path = item.data(0, PATH_ROLE)
        if path:
            self.open_doc(path)

    def _toc_clicked(self, item: QListWidgetItem) -> None:
        self.scroll_to(item.data(PATH_ROLE))

    # -- searching ---------------------------------------------------------------------

    def focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def run_search(self) -> None:
        query = self.search.text().strip()
        if not query:
            self.lists.setCurrentWidget(self.tree)
            if self.web is not None:
                self.web.page().findText("")
            return
        self.hits.clear()
        found = ds.search(self.docs, query)
        for hit in found:
            item = QListWidgetItem()
            item.setData(PATH_ROLE, hit.doc.path)
            label = QLabel(
                f"<div style='font-weight:600'>{html.escape(hit.doc.title)}</div>"
                f"<div style='color:{self.colours.get('ink-3', '#888')}; font-size:11px'>"
                f"{html.escape(hit.doc.path)}</div>"
                f"<div style='color:{self.colours.get('ink-2', '#666')}; font-size:12px'>"
                f"{hit.snippet}</div>"
            )
            label.setWordWrap(True)
            label.setContentsMargins(6, 6, 6, 6)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.hits.addItem(item)
            item.setSizeHint(label.sizeHint().grownBy(QMargins(0, 2, 0, 2)))
            self.hits.setItemWidget(item, label)
        if not found:
            empty = QListWidgetItem(f"Nothing has “{query}”.")
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self.hits.addItem(empty)
        self.lists.setCurrentWidget(self.hits)

    def open_first_hit(self) -> None:
        if self.hits.count() and self.hits.item(0).data(PATH_ROLE):
            self._hit_clicked(self.hits.item(0))

    def _hit_clicked(self, item: QListWidgetItem) -> None:
        path = item.data(PATH_ROLE)
        if not path:
            return
        words = self.search.text().strip()
        doc = self.by_path[path]
        find = (
            words if words.lower() in doc.text.lower() else max(words.split(), key=len)
        )
        if self.web is None:
            self.start(self.model)
        self.open_doc(path, find=find)

    # -- for the class panel -------------------------------------------------------------

    def mentions(self, name: str) -> list[ds.Doc]:
        """The pages that name a class."""
        return ds.mentions(self.docs, name)
