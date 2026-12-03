"""The documentation as the Docs page shows it: found, ordered, searched and rendered.

No Qt here, so it is tested on its own. The pages are the checkout's own Markdown:
everything under ``docs/`` (what ``mkdocs`` builds), and the READMEs and the changelog
elsewhere in the repository. They are read again whenever one changes.

- **Order:** a folder is its ``index.md``, and its pages come in the order that
  ``index.md`` links to them; a page it does not link to comes after, by title.
- **Rendering:** Python-Markdown with what ``mkdocs`` uses (tables, fenced code, a
  table of contents with the same anchors), code coloured by Pygments. A ``::: module``
  line, which ``mkdocstrings`` turns into that module's API, becomes the classes the
  diagram read from that module. A class name in backticks links to the class.
"""

from __future__ import annotations

import html
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import markdown
from pygments.formatters import HtmlFormatter

DOCS = "docs"
# Markdown elsewhere in the repository that is worth reading; found, not listed by hand.
_SKIP = {
    ".git",
    ".pixi",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    "site",
    "out",
    "vendor",
    "__pycache__",
    DOCS,
}
_HEADING = re.compile(r"^#\s+(.+?)\s*#*\s*$", re.MULTILINE)
_LINK = re.compile(r"\]\(([^)\s#]+\.md)(?:#[^)]*)?\)")
_API = re.compile(r"^:::\s+([\w.]+)\s*$", re.MULTILINE)


@dataclass
class Doc:
    """One Markdown file: where it is, its title and its text."""

    path: str  # relative to the checkout, with /
    title: str
    text: str


@dataclass
class Node:
    """A line of the tree: a page, or a folder that is its ``index.md``."""

    title: str
    path: str | None  # the page it opens; None for a heading that opens nothing
    children: list[Node] = field(default_factory=list)


@dataclass
class Rendered:
    """A page as HTML, with its headings for the table of contents."""

    body: str
    toc: list[tuple[int, str, str]]  # level, anchor, text
    has_api: bool


@dataclass
class Hit:
    """A page a search found, with a line of it to show."""

    doc: Doc
    snippet: str  # HTML, the words found in <b>
    score: int


# -- finding the pages ---------------------------------------------------------------------


def title_of(text: str, path: str) -> str:
    """The page's first heading, or its file name made readable."""
    if match := _HEADING.search(text):
        return re.sub(r"[`*_]", "", match.group(1)).strip()
    stem = PurePosixPath(path).stem
    if stem.lower() in ("readme", "index"):
        parent = PurePosixPath(path).parent.name
        return parent.replace("-", " ").replace("_", " ").capitalize() or stem
    return stem.replace("-", " ").replace("_", " ").capitalize()


def collect(repo: Path) -> list[Doc]:
    """Every page: ``docs/`` first, then the rest of the repository's Markdown."""
    found: list[Doc] = []
    docs = repo / DOCS
    paths = sorted(docs.rglob("*.md")) if docs.is_dir() else []
    for root, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP and not d.startswith("."))
        paths += [Path(root) / f for f in sorted(files) if f.endswith(".md")]
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = path.relative_to(repo).as_posix()
        found.append(Doc(rel, title_of(text, rel), text))
    return found


def outline(docs: Iterable[Doc]) -> list[Node]:
    """The tree: the documentation as ``mkdocs`` would order it, then the repository."""
    by_path = {doc.path: doc for doc in docs}
    roots: list[Node] = []
    if f"{DOCS}/index.md" in by_path or any(p.startswith(f"{DOCS}/") for p in by_path):
        roots.append(_folder(PurePosixPath(DOCS), by_path, "Documentation"))
    rest = [doc for p, doc in by_path.items() if not p.startswith(f"{DOCS}/")]
    if rest:
        top = sorted(
            rest, key=lambda d: (d.path.count("/"), d.path != "README.md", d.path)
        )
        roots.append(
            Node(
                "In the repository",
                None,
                [Node(_repo_title(doc), doc.path) for doc in top],
            )
        )
    return roots


def _repo_title(doc: Doc) -> str:
    folder = str(PurePosixPath(doc.path).parent)
    return doc.title if folder == "." else f"{doc.title}  ·  {folder}"


def _folder(folder: PurePosixPath, by_path: dict[str, Doc], fallback: str) -> Node:
    index = by_path.get(str(folder / "index.md"))
    node = Node(index.title if index else fallback, index.path if index else None)
    pages = [
        doc
        for p, doc in by_path.items()
        if PurePosixPath(p).parent == folder and PurePosixPath(p).name != "index.md"
    ]
    below = [
        PurePosixPath(p).relative_to(folder)
        for p in by_path
        if PurePosixPath(p).is_relative_to(folder)
    ]
    subfolders = sorted({folder / rel.parts[0] for rel in below if len(rel.parts) > 1})
    children = [Node(doc.title, doc.path) for doc in pages] + [
        _folder(sub, by_path, sub.name.replace("-", " ").capitalize())
        for sub in subfolders
    ]
    node.children = _in_linked_order(children, index, folder)
    return node


def _in_linked_order(
    children: list[Node], index: Doc | None, folder: PurePosixPath
) -> list[Node]:
    """The order the folder's ``index.md`` links to them; the others after, by title."""
    linked: list[str] = []
    if index is not None:
        for target in _LINK.findall(index.text):
            path = _normal(folder / target)
            if path not in linked:
                linked.append(path)

    def key(node: Node) -> tuple[int, str]:
        path = node.path or ""
        return (
            (linked.index(path), "")
            if path in linked
            else (len(linked), node.title.lower())
        )

    return sorted(children, key=key)


def _normal(path: PurePosixPath) -> str:
    parts: list[str] = []
    for part in path.parts:
        if part == "..":
            if parts:
                parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts)


def mentions(docs: Iterable[Doc], name: str) -> list[Doc]:
    """The pages that name a class in backticks: ``Name``, ``Name.attr`` or ``Name(...)``."""
    pattern = re.compile(r"`" + re.escape(name) + r"(?:[.(][^`\n]*)?`")
    return [doc for doc in docs if pattern.search(doc.text)]


# -- searching -------------------------------------------------------------------------------


def search(docs: Iterable[Doc], query: str, limit: int = 40) -> list[Hit]:
    """The pages that hold every word of ``query`` where a word starts, the best first.

    ``own`` finds "own" and ``stages_own_files``, not "down". A page with the whole
    phrase, or a word in its title, comes first.
    """
    words = [w for w in query.lower().split() if w]
    if not words:
        return []
    patterns = [_starts(w) for w in words]
    phrase = re.compile(
        r"(?<![a-z0-9])" + r"[\s_-]+".join(re.escape(w) for w in words), re.IGNORECASE
    )
    hits = []
    for doc in docs:
        title = doc.title.lower()
        counts = [len(p.findall(doc.text)) + len(p.findall(title)) for p in patterns]
        if not all(counts):
            continue
        score = sum(counts)
        score += 20 * sum(1 for p in patterns if p.search(title))
        score += 50 * len(phrase.findall(doc.text)) if len(words) > 1 else 0
        hits.append(Hit(doc, snippet(doc.text, words), score))
    hits.sort(key=lambda h: (-h.score, h.doc.title.lower()))
    return hits[:limit]


def _starts(word: str) -> re.Pattern[str]:
    """``word`` where a word starts: after anything but a letter or a digit."""
    return re.compile(r"(?<![a-zA-Z0-9])" + re.escape(word), re.IGNORECASE)


def snippet(text: str, words: list[str], width: int = 110) -> str:
    """The line around the words found (the whole phrase if it is there), in bold."""
    plain = re.sub(r"\s+", " ", re.sub(r"[`*#>|]", "", text))
    phrase = re.compile(
        r"(?<![a-zA-Z0-9])" + r"[\s_-]+".join(re.escape(w) for w in words),
        re.IGNORECASE,
    )
    found = phrase.search(plain) or next(
        (m for w in words if (m := _starts(w).search(plain))), None
    )
    at = found.start() if found else 0
    start = max(0, at - width // 3)
    part = plain[start : start + width].strip()
    part = ("…" if start else "") + part + ("…" if start + width < len(plain) else "")
    escaped = html.escape(part)
    for w in sorted(words, key=len, reverse=True):
        escaped = re.sub(
            r"(?<![a-zA-Z0-9])(" + re.escape(html.escape(w)) + ")",
            r"<b>\1</b>",
            escaped,
            flags=re.IGNORECASE,
        )
    return escaped


# -- rendering -------------------------------------------------------------------------------


def render(
    text: str,
    *,
    names: Iterable[str] = (),
    api: Callable[[str], str] | None = None,
) -> Rendered:
    """A page's Markdown as HTML, with its table of contents.

    ``names`` are class names to link (``?class=Name``), ``api`` renders a
    ``::: module`` line.
    """
    modules: list[str] = []

    def placeholder(match: re.Match[str]) -> str:
        modules.append(match.group(1))
        return f"\n\nINTERCEDEAPI{len(modules) - 1}\n\n"

    source = _API.sub(placeholder, text)
    md = markdown.Markdown(
        extensions=["tables", "fenced_code", "codehilite", "toc", "sane_lists"],
        extension_configs={
            "codehilite": {"css_class": "codehilite", "guess_lang": False},
            "toc": {"permalink": False},
        },
    )
    body = md.convert(source)
    for number, module in enumerate(modules):
        block = (
            api(module)
            if api
            else f"<p class='muted'>The API of <code>{module}</code>.</p>"
        )
        body = body.replace(f"<p>INTERCEDEAPI{number}</p>", block)
    body = _tasks(body)
    body = _class_links(body, set(names))
    toc: list[tuple[int, str, str]] = []
    _flatten(getattr(md, "toc_tokens", []), toc)
    return Rendered(body, toc, bool(modules))


def _flatten(tokens: list[dict[str, Any]], into: list[tuple[int, str, str]]) -> None:
    for token in tokens:
        into.append((token["level"], token["id"], html.unescape(token["name"])))
        _flatten(token.get("children", []), into)


def _tasks(body: str) -> str:
    """``- [ ]`` and ``- [x]`` as boxes, as GitHub draws them."""
    body = re.sub(r"<li>\[ \]\s*", '<li class="task"><span class="box"></span>', body)
    return re.sub(
        r"<li>\[[xX]\]\s*", '<li class="task"><span class="box done">✓</span>', body
    )


def _class_links(body: str, names: set[str]) -> str:
    """Inline ``Name``, ``Name.attr`` or ``Name()`` links to the class ``Name``."""
    if not names:
        return body
    parts = re.split(r"(<pre[\s\S]*?</pre>)", body)

    def link(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in names:
            return match.group(0)
        return (
            f'<a class="class" href="?class={name}" title="Show {name} in the diagram">'
            f"{match.group(0)}</a>"
        )

    pattern = re.compile(r"<code>([A-Za-z_]\w*)(?:\.[\w.]+)?(?:\(\))?</code>")
    return "".join(
        part if part.startswith("<pre") else pattern.sub(link, part) for part in parts
    )


def api_html(module: str, model: dict[str, Any] | None) -> str:
    """The classes the diagram read from ``module``, as ``mkdocstrings`` lists them."""
    if model is None:
        return (
            f"<div class='api'><p class='muted'>The classes of <code>{html.escape(module)}"
            "</code> are being read from the code…</p></div>"
        )
    classes = [
        c
        for c in model.get("classes", [])
        if c.get("module") == module and not c["name"].startswith("_")
    ]
    classes.sort(key=lambda c: int(c.get("where", ":0").rsplit(":", 1)[-1] or 0))
    if not classes:
        return (
            f"<div class='api'><p class='muted'><code>{html.escape(module)}</code> "
            "defines no class the diagram shows: its functions are in its source.</p></div>"
        )
    out = ["<div class='api'>"]
    for c in classes:
        name = html.escape(c["name"])
        out.append(
            f"<section class='member' id='{name}'>"
            f"<h3 class='api-name'><span class='kind {html.escape(c['kind'])}'>"
            f"{html.escape(c['kind'])}</span> "
            f"<a class='class' href='?class={name}' title='Show {name} in the diagram'>{name}</a></h3>"
        )
        if c.get("doc"):
            out.append(_docstring(c["doc"]))
        fields = [f for f in c.get("fields", []) if not f.get("private")]
        if fields:
            out.append("<table class='fields'><tbody>")
            for f in fields:
                out.append(
                    f"<tr><td><code>{html.escape(f['name'])}</code></td>"
                    f"<td><code class='type'>{html.escape(f.get('type') or '')}</code></td></tr>"
                )
            out.append("</tbody></table>")
        methods = [m for m in c.get("methods", []) if not m.get("private")]
        for m in methods:
            prefix = "async " if m.get("async") else ""
            signature = m.get("signature") or f"{m['name']}()"
            out.append(
                f"<div class='method'><code>{prefix}{html.escape(signature)}</code>"
            )
            if m.get("doc"):
                out.append(_docstring(m["doc"].split("\n\n")[0]))
            out.append("</div>")
        out.append("</section>")
    out.append("</div>")
    return "".join(out)


def _docstring(text: str) -> str:
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    rendered = []
    for p in paragraphs:
        escaped = html.escape(" ".join(p.split()))
        escaped = re.sub(r"``(.+?)``", r"<code>\1</code>", escaped)
        rendered.append(f"<p>{escaped}</p>")
    return "<div class='docstring'>" + "".join(rendered) + "</div>"


# -- the page around it ------------------------------------------------------------------------


def pygments_css(dark: bool) -> str:
    style = "github-dark" if dark else "default"
    try:
        return HtmlFormatter(style=style).get_style_defs(".codehilite")
    except Exception:  # an older Pygments without the style
        return HtmlFormatter().get_style_defs(".codehilite")


def page(
    rendered: Rendered,
    colours: dict[str, str],
    *,
    dark: bool,
    sans: str,
    mono: str,
    anchor: str = "",
    scroll: float = 0.0,
) -> str:
    """The whole HTML page, in the app's colours.

    It reports the heading being read through ``document.title`` (``at:<anchor>``),
    so the table of contents can follow without a channel to the page.
    """
    c = colours
    css = f"""
    :root {{ color-scheme: {"dark" if dark else "light"}; }}
    html {{ background: {c["bg"]}; }}
    body {{ margin: 0; padding: 34px 48px 120px; color: {c["ink"]};
           font: 15.5px/1.65 "{sans}", sans-serif; }}
    main {{ max-width: 860px; margin: 0 auto; }}
    h1, h2, h3, h4 {{ line-height: 1.3; scroll-margin-top: 20px; }}
    h1 {{ font-size: 30px; margin: 0 0 18px; letter-spacing: -0.3px; }}
    h2 {{ font-size: 22px; margin: 38px 0 12px; padding-bottom: 6px;
          border-bottom: 1px solid {c["line-2"]}; }}
    h3 {{ font-size: 18px; margin: 28px 0 8px; }}
    h4 {{ font-size: 15.5px; margin: 22px 0 6px; }}
    p, ul, ol, table, pre, blockquote {{ margin: 0 0 14px; }}
    a {{ color: {c["accent"]}; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    a.class {{ color: {c["accent"]}; }}
    a.class code {{ color: {c["accent"]}; border-bottom: 1.5px dotted {c["accent"]};
                    border-radius: 5px 5px 0 0; }}
    a.class:hover {{ text-decoration: none; }}
    a.class:hover code {{ border-bottom-style: solid; }}
    code {{ font: 13.5px "{mono}", monospace; background: {c["panel-2"]};
            padding: 1.5px 5px; border-radius: 5px; }}
    pre {{ background: {c["panel"]}; border: 1px solid {c["line-2"]}; border-radius: 10px;
           padding: 14px 16px; overflow-x: auto; line-height: 1.5; }}
    pre code, .codehilite code {{ background: none; padding: 0; font-size: 13px; }}
    .codehilite {{ background: none !important; }}
    .codehilite pre {{ background: {c["panel"]}; }}
    table {{ border-collapse: collapse; width: 100%; font-size: 14.5px; }}
    th, td {{ border: 1px solid {c["line"]}; padding: 7px 10px; text-align: left;
              vertical-align: top; }}
    th {{ background: {c["panel-2"]}; font-weight: 700; }}
    tr:nth-child(even) td {{ background: {c["panel"]}; }}
    blockquote {{ border-left: 3px solid {c["accent"]}; margin-left: 0; padding: 4px 16px;
                  color: {c["ink-2"]}; background: {c["panel"]}; border-radius: 0 8px 8px 0; }}
    hr {{ border: none; border-top: 1px solid {c["line-2"]}; margin: 28px 0; }}
    img {{ max-width: 100%; }}
    li {{ margin: 3px 0; }}
    li.task {{ list-style: none; margin-left: -22px; }}
    .box {{ display: inline-block; width: 14px; height: 14px; border: 1.5px solid {c["line"]};
            border-radius: 4px; margin-right: 8px; vertical-align: -2px; font-size: 11px;
            line-height: 14px; text-align: center; color: #fff; }}
    .box.done {{ background: {c["done"]}; border-color: {c["done"]}; }}
    .muted {{ color: {c["ink-3"]}; font-style: italic; }}
    .api {{ margin: 10px 0 24px; }}
    .member {{ background: {c["panel"]}; border: 1px solid {c["line-2"]}; border-radius: 12px;
               padding: 4px 18px 10px; margin: 0 0 14px; }}
    .api-name {{ font: 600 16px "{mono}", monospace; margin: 12px 0 6px; border: none; }}
    .kind {{ font: 700 10.5px "{sans}", sans-serif; text-transform: uppercase;
             letter-spacing: .8px; padding: 2px 7px; border-radius: 6px; vertical-align: 2px;
             background: {c["panel-2"]}; color: {c["ink-2"]}; }}
    .kind.protocol {{ color: {c["accent"]}; }}
    .kind.model, .kind.dataclass {{ color: {c["done"]}; }}
    .kind.enumeration {{ color: {c["waiting"]}; }}
    .kind.exception {{ color: {c["failed"]}; }}
    .docstring p {{ margin: 4px 0 8px; color: {c["ink-2"]}; }}
    table.fields {{ width: auto; margin: 6px 0 10px; }}
    table.fields td {{ border: none; padding: 2px 14px 2px 0; background: none !important; }}
    code.type {{ background: none; color: {c["ink-2"]}; }}
    .method {{ margin: 8px 0; }}
    .method > code {{ font-weight: 600; }}
    .method .docstring p {{ margin: 2px 0 0 14px; font-size: 14px; }}
    ::selection {{ background: {c["accent"]}; color: #fff; }}
    {pygments_css(dark)}
    """
    script = f"""
    const heads = [...document.querySelectorAll("h1[id],h2[id],h3[id],h4[id]")];
    let last = null;
    function spy() {{
      let at = heads.length ? heads[0].id : "";
      for (const h of heads) {{ if (h.getBoundingClientRect().top < 110) at = h.id; else break; }}
      if (at !== last) {{ last = at; document.title = "at:" + at; }}
    }}
    addEventListener("scroll", spy, {{ passive: true }});
    addEventListener("load", () => {{
      const target = {_js(anchor)};
      const element = target && document.getElementById(target);
      if (element) element.scrollIntoView();
      else if ({scroll}) scrollTo(0, {scroll});
      spy();
    }});
    """
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<style>{css}</style></head><body><main>{rendered.body}</main>"
        f"<script>{script}</script></body></html>"
    )


def _js(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
