# The desktop app

interCEde on the desktop, read from a checkout. A rail on the left switches between four pages
(**Ctrl+1** to **Ctrl+4**):

- **Classes:** the demo's class diagram (`/classes`), with everything the web page does. It is
  quicker because Graphviz lays out the diagram and Qt draws it, and it stays current: it reads
  the code again whenever a file under `src/intercede` changes or another branch is checked out.
- **Trace:** one call followed through the code and back ([Trace a call](#trace-a-call)).
- **Present:** the presentation, the demo site of `pixi run demo`, in the app
  ([The presentation](#the-presentation)).
- **Docs:** the documentation, as a site ([The docs](#the-docs)).

## Install

From the checkout the app should read, on the demo branch (where `demo/` is):

```sh
python3 demo/desktop/install.py
```

This copies the app to `~/.local/share/intercede-classes/` with an environment of its own (Python,
PySide6 with Qt WebEngine, Graphviz, Markdown and Pygments, from conda-forge through `pixi`), and
adds the `intercede-classes` command and *interCEde* to the app menu. Since the app is copied out of `demo/`, it keeps working when
another branch is checked out: it reads the code of whatever branch is checked out in that
checkout.

To update the app after a change to `demo/desktop/`, run the installer again.
`python3 demo/desktop/install.py --uninstall` removes it.

`intercede-classes --class SubmissionSpec` opens a class directly (as `/classes#SubmissionSpec`
does), and `--repo PATH` reads another checkout.

## The class diagram

The same as the web page: areas and their *only*, fields and methods, private members, "uses"
arrows, exceptions; find a class; a class's panel with its docstring, fields, methods and
relations; *Only its neighbours*; *Source*; *Centre*; drag to move, the wheel or **+/−** to zoom,
**0** to fit; the Mermaid text to copy, save or view. Settings are kept between runs.

New:

- **It follows the code.** A change to a file of the package is in the diagram about a second
  later; the caption says which branch it was read from, and when. **F5** reads it again by hand.
- **Open** opens the class in VS Code (`code -g`), or in the default editor.
- The theme follows the system, or is set to light or dark.
- A chosen class's arrows are drawn in blue and the others fade, so what it touches stands
  out. The source view has line numbers.
- **The whole package at once.** An area inside another (`_backends.batch.scheduler` in
  `_backends.batch`) is drawn inside its frame. Arrows of one kind from one area to another
  are drawn as one, from frame to frame, labelled with how many it stands for (×8); hover it
  for the list. A chosen class's own arrows are still drawn, each on its own, in blue.
  *Group arrows between areas* switches this off; a class's neighbours and a traced call
  always show every arrow.
- Zoomed out too far to read the boxes, each area's name is written large over its frame, so
  the drawing reads as a map. **Double-click** a frame to zoom to it, and an empty spot to fit
  everything again.
- While the drawing is dragged or zoomed, its lines are drawn plainly (no smoothing, no dashes),
  which keeps it quick on a large screen; a moment after it stops it is drawn in full again.

## Trace a call

**Trace a call** (the switch at the top of the side bar) shows how one call travels through the
code: from the backend's method, through every layer, out of the process as a command or a
request, and back with its answer to the value the call returns.

1. Choose where: **the fake backend** (in memory, nothing to start), or **an integration stack**
   (`tests/integration/stacks.yml`), built as the integration suite builds it. A stack must be
   running (`●`); if it is not, the side bar says how to start it. A stack the suite reaches only
   from inside its container is not offered.
2. Choose the operation, then **Trace**. An operation that needs a job first gets one, as the
   suite does: a job is submitted and waited for until it runs or has ended. Afterwards the jobs
   are purged.
3. Follow it:
   - **the calls**, as a tree: what each returned or raised, how long it took, and, marked, each
     command, request or file copy that left the process, with its answer;
   - **the code** of the selected call, at the line the run is at, with the lines where it makes
     its calls marked; its arguments, its return value, who called it and what it called;
   - **step by step**: → and ← go into each call and out of it again, as a debugger would have
     gone; Shift+→ steps over a call. Clicking a call in the tree goes to it.
4. **Show in diagram** draws the classes the call went through, numbered in the order it reached
   them, with an arrow for each class calling another, labelled with the methods it called.

It names no backend: the targets come from the registry and the stacks, and what leaves the
process is recorded where it leaves (a program started, `httpx`, `asyncssh`), whichever backend
sends it. Every function of `intercede` that runs is recorded with Python's `sys.monitoring`, in
the checkout's own Python (`trace.py`). The trace is recorded again when the code changes.

## The presentation

**Present** shows the demo site (see [../README.md](../README.md)), the same pages as in a
browser. The first time the page is opened, the app starts the demo's server from the checkout, as
`pixi run demo` does (`.pixi/envs/demo`, port 8470), and stops it when the app closes; on Linux
the server also ends when the app crashes, so none is left behind. A server already running on
that port, started by hand, is used as it is and left running.

- The bar above it says whether the server runs. **Restart server** starts it again with the code
  as it is now: after a change to the code or another branch, the bar says a restart is due (it
  never restarts by itself, so a talk is not interrupted). The code button shows the server's
  output; it opens by itself when the server stops.
- Without the demo environment, the page offers to install it (`pixi install -e demo`). On a
  branch without `demo/`, it says so.
- The site's **Classes** opens the class in the app's diagram; a link to another site opens in the
  browser; the site follows the app's theme.
- **F11** (or the last button) shows only the site, full screen, for presenting; **Ctrl+=**,
  **Ctrl+-** and **Ctrl+0** zoom it, for a projector. **F5** reloads it. The site's own keys
  (←/→, 1–9, Esc) work as in a browser.

Qt WebEngine draws in software (`--disable-gpu`): from this environment its GPU process cannot use
the desktop's graphics drivers and crashes. To try otherwise, set `QTWEBENGINE_CHROMIUM_FLAGS`.

## The docs

**Docs** shows the checkout's Markdown as a documentation site: everything under `docs/`, the
pages `mkdocs` builds, and the READMEs and the changelog elsewhere in the repository.

- **On the left**, the pages in the order each folder's `index.md` links to them; a page its
  index does not link to comes after. **Search** (Ctrl+F) finds pages by the start of a word, the
  whole phrase first, and marks it on the page.
- **On the right**, the page's headings; the one you are reading is marked as you scroll.
- **Links**: to another page, it opens here (**Alt+←/→** back and forward); to a file of the
  repository, the file opens in the editor; to another site, the browser. A class name in
  backticks, such as `SubmissionSpec`, opens the class in the diagram, and a class's panel there
  lists the pages that name it.
- **The API reference**: where `mkdocstrings` would put a module's API (`::: intercede.models`),
  the page shows that module's classes as the diagram read them, with their fields and methods.
- **It follows the files**: a page is shown again when its file is saved, so it also previews an
  edit; **Ctrl+E** opens the page in the editor.

## Why it is quick

| | web page | app |
| --- | --- | --- |
| opening, diagram drawn | 2.5–2.8 s | 0.25 s (1 s the very first time) |
| a view not drawn before ("uses", members) | 1.2–3 s | about 0.2 s |
| a view drawn before, also after a restart | 1.2–3 s | 15–30 ms |
| one step of panning or zooming, painted | — | 7–14 ms |

Measured on the development laptop, with the 84 classes of the package.

- **Graphviz instead of Mermaid.** `dot` lays out the whole package in 0.06–0.2 s, where Mermaid
  takes 1–3 s, and it runs in its own process, so the window never waits for it.
- **Layouts are kept.** Each one is stored by its input (the classes, the switches and the box
  sizes) in `~/.cache/intercede/`, so a view seen before is drawn without laying it out again.
- **The last model read opens the window.** Reading the code takes about 0.8 s, because it imports
  the package; that happens behind the diagram, which is redrawn only if the code changed.
- **Qt draws it.** Each box is painted once per zoom level and then only moved.

## How it works

| file | what |
| --- | --- |
| `trace.py` | run by the checkout's own Python: records one call on the fake or a stack, as JSON |
| `journey.py` | the Trace page: the call tree, the code, stepping, the path on the diagram |
| `extract.py` | run by the checkout's own Python (`.pixi/envs/py313`): prints the model of `demo/classes.py`, and each class's source, as JSON |
| `diagram.py` | what is drawn, the Mermaid text, the Graphviz input and reading its layout; no Qt, tested on its own |
| `items.py` | the boxes, arrows and areas as Qt items |
| `style.py` | the look: the colours of `static/style.css`, fonts, icons, the stylesheet, the switch |
| `widgets.py` | the canvas and its floating controls, the code view, an area's row |
| `work.py` | reading the code and laying it out, in processes of their own, and the layouts kept |
| `docsite.py` | the docs: finding, ordering, searching and rendering the Markdown; no Qt, tested on its own |
| `docs.py` | the Docs page |
| `present.py` | the Presentation page, and starting the demo's server |
| `web.py` | the web view both use, which hands links to the app |
| `window.py` | the window: the rail, what is drawn, the class panel, following the code |
| `install.py` | the installer |
| `pixi.toml` | the app's environment |

The model comes from the same `demo/classes.py` as the web page, so both show the same classes and
relations.

## Tests

```sh
pixi run -e demo demo-test                                                     # diagram.py
pixi run --manifest-path demo/desktop/pixi.toml pytest demo/tests/test_desktop_window.py \
    demo/tests/test_desktop_docs.py
```
