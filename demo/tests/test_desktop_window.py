"""The desktop app's window, offscreen; it needs Qt, so it runs in the app's own environment.

``pixi run --manifest-path demo/desktop/pixi.toml pytest demo/tests/test_desktop_window.py``
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Qt WebEngine draws offscreen only in software, and without the sandbox's GPU process.
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu --no-sandbox")

from PySide6.QtCore import (  # noqa: E402
    QCoreApplication,
    QEventLoop,
    QPoint,
    QPointF,
    Qt,
    QUrl,
)
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QStyleOptionGraphicsItem,
)

from demo.desktop.present import PresentPage  # noqa: E402
from demo.desktop.window import Window, checkout_python  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    os.environ["XDG_CACHE_HOME"] = str(tmp_path_factory.mktemp("cache"))
    os.environ["XDG_CONFIG_HOME"] = str(tmp_path_factory.mktemp("config"))
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication.instance() or QApplication([])
    app.setOrganizationName("intercede-test")
    app.setApplicationName("classes-window-test")
    return app


def _until(app, condition, timeout=30.0):
    end = time.monotonic() + timeout
    while not condition():
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if time.monotonic() > end:
            pytest.fail("the window did not get there in time")


@pytest.fixture
def window(app):
    dot = str(Path(sys.prefix) / "bin" / "dot")
    window = Window(
        REPO,
        checkout_python(REPO),
        dot if os.access(dot, os.X_OK) else shutil.which("dot"),
        None,
    )
    window.resize(1400, 900)
    window.show()
    _until(app, lambda: window.items and window.reader.process is None)
    yield window
    window.close()


def test_every_class_the_code_has_is_drawn(window):
    assert window.model is not None
    assert len(window.items) == len(window.model["classes"])
    assert "arrows" in window.canvas.status.text()


def test_a_class_not_drawn_is_shown_with_its_neighbours(app, window):
    window.switches["exceptions"].setChecked(False)
    _until(app, lambda: all(i.kind != "exception" for i in window.items.values()))
    error = next(c for c in window.model["classes"] if c["kind"] == "exception")
    window.go(error["id"])
    _until(app, lambda: window.chosen == error["id"])
    assert window.focus == error["id"] and error["id"] in window.items
    assert window.detail.isVisible() and window.detail_name.text() == error["name"]
    window.unfocus()
    window.switches["exceptions"].setChecked(True)
    _until(app, lambda: len(window.items) == len(window.model["classes"]))


def test_arrows_between_areas_are_grouped_and_a_chosen_class_shows_its_own(app, window):
    grouped = [e for e in window.edges if e.grouped]
    assert grouped and "grouped by area" in window.canvas.status.text()
    assert len(window.edges) + sum(len(e.grouped) - 1 for e in grouped) == len(
        window.shown[1]
    )
    member = grouped[0].grouped[0]
    assert window.by_id[member["from"]]["name"] in grouped[0].toolTip()
    window.choose(member["from"])
    own = [(e.ends, e.kind) for e in window.direct]
    assert ((member["from"], member["to"]), member["kind"]) in own
    assert all(e.lit for e in window.direct) and not any(e.lit for e in grouped)
    window.choose(None)
    assert window.direct == []

    window.switches["grouped"].setChecked(False)
    _until(app, lambda: not any(e.grouped for e in window.edges) and window.edges)
    assert len(window.edges) == len(window.shown[1])
    window.switches["grouped"].setChecked(True)
    _until(app, lambda: any(e.grouped for e in window.edges))


def test_a_double_click_fits_the_innermost_area_there_and_outside_them_everything(
    app, window
):
    from PySide6.QtTest import QTest

    from demo.desktop.items import AreaItem

    canvas = window.canvas
    areas = [i for i in window.scene.items() if isinstance(i, AreaItem)]
    inner = min(areas, key=lambda a: a.rect.width() * a.rect.height())
    canvas.fit()
    whole = canvas.scale_now()
    corner = canvas.mapFromScene(inner.rect.topLeft()) + QPoint(3, 3)  # its title
    QTest.mouseDClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=corner)
    assert canvas.scale_now() > whole
    centre = canvas.mapToScene(canvas.viewport().rect().center())
    assert inner.rect.contains(centre)
    canvas.centerOn(canvas.bounds.bottomRight())
    outside = canvas.mapFromScene(canvas.bounds.bottomRight() + QPointF(5, 5))
    QTest.mouseDClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=outside)
    assert abs(canvas.scale_now() - whole) < 1e-6


def test_the_view_is_drawn_plainly_while_it_moves_and_in_full_once_still(app, window):
    from PySide6.QtGui import QPainter

    from demo.desktop.widgets import SETTLE_MS

    canvas = window.canvas
    smooth = QPainter.RenderHint.Antialiasing
    assert canvas.renderHints() & smooth
    canvas.zoom(1.1)
    assert not canvas.renderHints() & smooth
    canvas.zoom(1 / 1.1)  # still moving: it waits again
    end = time.monotonic() + SETTLE_MS / 1000 * 0.6
    while time.monotonic() < end:
        app.processEvents()
    assert not canvas.renderHints() & smooth
    _until(app, lambda: canvas.renderHints() & smooth, timeout=2)


def test_a_dashed_arrow_is_drawn_solid_while_the_view_moves(app):
    from PySide6.QtGui import QColor, QImage, QPainter

    from demo.desktop.items import EdgeItem, Fonts

    implements = {"kind": "implements", "from": "a", "to": "b"}
    line = [(10, 20), (100, 20), (200, 20), (290, 20)]
    edge = EdgeItem(implements, line, None, Fonts.default())

    def gaps(smooth: bool) -> int:
        image = QImage(300, 40, QImage.Format.Format_ARGB32)
        image.fill(QColor("white"))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, smooth)
        edge.paint(painter, QStyleOptionGraphicsItem())
        painter.end()
        drawn = [image.pixelColor(x, 20).lightness() < 250 for x in range(40, 260)]
        return sum(1 for a, b in zip(drawn, drawn[1:], strict=False) if a and not b)

    assert gaps(smooth=True) > 3  # dashed, as "implements" is
    assert gaps(smooth=False) == 0


def test_a_click_on_a_class_opens_its_panel_at_any_zoom(app, window):
    from PySide6.QtTest import QTest

    canvas = window.canvas
    for zoom in (canvas.fit, lambda: canvas._scaled(1.0)):  # its name over it, or not
        window.choose(None)
        zoom()
        item = next(iter(window.items.values()))
        canvas.centerOn(item)
        at = canvas.mapFromScene(item.mapToScene(item.boundingRect().center()))
        QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=at)
        assert window.chosen == item.cid
        assert window.detail.isVisible() and window.detail_name.text() == item.name
    window.choose(None)


def test_search_marks_what_it_finds(window):
    window.search.setText("Backend")
    window.searched("Backend")
    found = [i for i in window.items.values() if i.found]
    assert found and all("backend" in i.name.lower() for i in found)
    assert all(i.opacity() < 1 for i in window.items.values() if not i.found)
    window.search.clear()
    window.mark()


def test_a_traced_call_is_shown_and_drawn_on_the_diagram(app, window):
    window.show_page(1)
    page = window.trace_page
    _until(app, lambda: page.backends)
    page.choose_backend("fake")
    page.choose_operation("submit")
    page.run()
    _until(app, lambda: page.trace is not None)
    assert page.tree.topLevelItem(0).text(0) == "FakeBackend.submit"
    page.step_over()  # past the whole call, to its return
    assert page.events[page.position] == (0, "out")
    page.to_diagram()
    _until(app, lambda: window.path and "arrows" in window.canvas.status.text())
    assert window.pages.currentIndex() == 0
    assert {window.by_id[c]["name"] for c in window.path} >= {"FakeBackend"}
    window.unfocus()


def test_the_buttons_do_what_they_say_when_clicked(app, window):
    """Clicked for real: Qt passes ``checked`` to a slot, which must not end up as an argument."""
    dark = next(b for b in window.themes.buttons() if b.property("theme") == "dark")
    dark.click()
    assert window.theme_choice == "dark"
    assert window.stored.value("theme") == "dark"
    system = next(b for b in window.themes.buttons() if b.property("theme") == "system")
    system.click()

    area, row = next(iter(window.area_rows.items()))
    row.only.click()
    _until(
        app,
        lambda: (
            "arrows" in window.canvas.status.text()
            or "Nothing" in window.canvas.status.text()
        ),
    )
    assert window.settings.hidden == {a["name"] for a in window.model["areas"]} - {area}
    window.set_all(True)
    _until(app, lambda: len(window.items) == len(window.model["classes"]))


def test_the_rail_shows_each_page(app, window, monkeypatch):
    monkeypatch.setattr(window.present_page, "start", lambda: None)  # no demo server
    for page, button in enumerate(window.rail_buttons):
        button.click()
        assert window.pages.currentIndex() == page
        assert all(b.isChecked() == (b is button) for b in window.rail_buttons)
    window.rail_buttons[0].click()


def _click(app, view, selector):
    """Click a link in a web view as a reader does: through the page, not around it."""
    done = []
    view.page().runJavaScript(
        f"document.querySelector({selector!r}).click(); true", 0, done.append
    )
    _until(app, lambda: done)


def _shown(app, docs, path):
    loaded = []
    docs.web.loadFinished.connect(loaded.append)
    docs.open_doc(path)
    _until(app, lambda: loaded)
    docs.web.loadFinished.disconnect(loaded.append)


def test_the_docs_follow_their_links_and_show_a_class_in_the_diagram(app, window):
    window.show_page(3)
    docs = window.docs_page
    _until(app, lambda: docs.web is not None and docs.current)
    _shown(app, docs, "docs/dev/reference/integration-stacks.md")
    assert docs.crumbs.text() == "docs › dev › reference › integration-stacks.md"
    assert docs.toc.count() >= 1

    # A link to another page opens it here, and Back goes back.
    _click(app, docs.web, 'a[href="integration-images.md"]')
    _until(app, lambda: docs.current == "docs/dev/reference/integration-images.md")
    assert docs.tree.currentItem().data(0, Qt.ItemDataRole.UserRole) == docs.current
    docs.back()
    assert docs.current == "docs/dev/reference/integration-stacks.md"

    # A class name links to the diagram, which shows that class.
    _shown(app, docs, "docs/dev/explanations/composed-backends.md")
    _click(app, docs.web, 'a[href^="?class="]')
    _until(app, lambda: window.pages.currentIndex() == 0)
    _until(app, lambda: window.chosen is not None)


def test_searching_the_docs_lists_the_pages_and_opens_one(app, window):
    window.show_page(3)
    docs = window.docs_page
    _until(app, lambda: docs.web is not None)
    docs.search.setText("integration stack")
    docs.run_search()
    assert docs.lists.currentWidget() is docs.hits and docs.hits.count() > 0
    docs.open_first_hit()
    assert "integration" in docs.current
    docs.search.clear()
    docs.run_search()
    assert docs.lists.currentWidget() is docs.tree
    window.show_page(0)


def test_the_presentation_says_why_it_cannot_start(app, tmp_path):
    """Without demo/, or without the demo environment, it says so, and starts nothing."""
    page = PresentPage(tmp_path)
    page.start()
    assert page.server.state == "absent" and page.server.process is None
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "__main__.py").write_text("")
    page.server.state = "stopped"
    page.server._launch()  # what start does when nothing answers on the port
    assert page.server.state == "missing"
    assert "pixi install -e demo" in page.explain.text()
    assert page.action.text().startswith("Install")


def test_the_presentations_class_link_opens_the_diagram(app, window):
    page = window.present_page
    name = window.model["classes"][0]["name"]
    page.decide(QUrl(f"http://127.0.0.1:8470/classes#{name}"), True)()
    assert window.pages.currentIndex() == 0
    _until(app, lambda: window.chosen and window.by_id[window.chosen]["name"] == name)
    assert page.decide(QUrl("http://127.0.0.1:8470/#job-board"), True) is None
