"""The desktop app's Docs page, without Qt: which pages, in what order, rendered and searched.

It needs Markdown and Pygments, so it runs in the app's own environment:
``pixi run --manifest-path demo/desktop/pixi.toml pytest demo/tests/test_desktop_docs.py``
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("markdown")

from demo.desktop import docsite as ds  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def site(tmp_path: Path) -> Path:
    """A small checkout: docs whose index lists its pages in an order of its own."""
    docs = tmp_path / "docs" / "guide"
    docs.mkdir(parents=True)
    (tmp_path / "docs" / "index.md").write_text("# Home\n\n- [Guide](guide/index.md)\n")
    (docs / "index.md").write_text(
        "# The guide\n\n- [Zebra first](zebra.md)\n- [Then apple](apple.md)\n"
    )
    (docs / "apple.md").write_text("# Apple\n\nThe `Submitter` submits.\n")
    (docs / "zebra.md").write_text("# Zebra\n\nNothing to see.\n")
    (docs / "mango.md").write_text("# Mango\n\nNot linked from the index.\n")
    (tmp_path / "README.md").write_text("# Read me\n")
    (tmp_path / ".pixi").mkdir()
    (tmp_path / ".pixi" / "README.md").write_text("# not ours\n")
    return tmp_path


def _titles(node: ds.Node) -> list[str]:
    return [child.title for child in node.children]


def test_pages_come_in_the_order_their_index_links_them(site: Path):
    docs = ds.collect(site)
    assert {d.path for d in docs} == {
        "docs/index.md",
        "docs/guide/index.md",
        "docs/guide/apple.md",
        "docs/guide/zebra.md",
        "docs/guide/mango.md",
        "README.md",
    }
    documentation, repository = ds.outline(docs)
    assert (documentation.title, documentation.path) == ("Home", "docs/index.md")
    guide = documentation.children[0]
    assert (guide.title, guide.path) == ("The guide", "docs/guide/index.md")
    assert _titles(guide) == ["Zebra", "Apple", "Mango"]  # linked first, then the rest
    assert _titles(repository) == ["Read me"]


def test_the_checkouts_own_docs_are_all_there():
    docs = ds.collect(REPO)
    paths = {d.path for d in docs}
    assert "docs/index.md" in paths and "README.md" in paths
    assert not any(p.startswith((".pixi/", "site/")) for p in paths)


def test_a_class_name_in_backticks_links_to_the_class_but_not_in_a_code_block():
    text = "Use `Submitter` or `Submitter.submit()`, not `submit`.\n\n```\nSubmitter\n```\n"
    body = ds.render(text, names={"Submitter"}).body
    assert body.count('href="?class=Submitter"') == 2
    assert "<code>submit</code>" in body


def test_a_mkdocstrings_line_becomes_the_classes_of_that_module():
    model = {
        "classes": [
            {
                "name": "Submitter",
                "module": "intercede.protocols",
                "kind": "protocol",
                "doc": "Submits one spec.\n\nMore.",
                "where": "src/intercede/protocols.py:10",
                "fields": [],
                "methods": [
                    {
                        "name": "submit",
                        "signature": "submit(spec) -> Submission",
                        "async": True,
                        "private": False,
                        "doc": "Submit it.",
                    }
                ],
            },
            {"name": "Other", "module": "intercede.models", "kind": "model"},
        ]
    }
    rendered = ds.render(
        "# API\n\n::: intercede.protocols\n",
        api=lambda module: ds.api_html(module, model),
    )
    assert rendered.has_api
    assert "async submit(spec) -&gt; Submission" in rendered.body
    assert "Other" not in rendered.body
    assert rendered.toc == [(1, "api", "API")]


def test_search_finds_words_where_they_start_and_the_phrase_first(site: Path):
    (site / "docs" / "guide" / "apple.md").write_text("# Apple\n\nIt stages own files.")
    docs = ds.collect(site)
    assert [h.doc.title for h in ds.search(docs, "own")] == ["Apple"]
    assert ds.search(docs, "wn") == []  # inside a word: "own" is not "wn"
    hit = ds.search(docs, "stages own")[0]
    assert hit.doc.title == "Apple" and "<b>stages</b>" in hit.snippet


def test_the_pages_that_name_a_class(site: Path):
    docs = ds.collect(site)
    assert [d.title for d in ds.mentions(docs, "Submitter")] == ["Apple"]
