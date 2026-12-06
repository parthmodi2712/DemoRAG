"""Turn a docs HTML page into structured sections and blocks.

Output model (JSON-serialisable):

    Page
      url, title, content_hash
      sections: [Section]
        heading, level, anchor, path (["Page title", "H2", "H3"])
        blocks: [Block]   type in {text, list, table, note, code}
                          code blocks keep their text byte-for-byte as on the page

The cleaner keeps the main article (`.td-content` on Docsy/Hugo sites, falling
back to <main>/<article>/<body>) and removes navigation, banners, feedback
widgets, footers, scripts and other page clutter.
"""

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import Comment, Doctype, ProcessingInstruction

# ---------- data model ----------


@dataclass
class Block:
    type: str  # text | list | table | note | code
    text: str
    language: str | None = None  # code only
    caption: str | None = None  # code only: file name shown above the example


@dataclass
class Section:
    heading: str
    level: int
    anchor: str
    path: list[str]
    blocks: list[Block] = field(default_factory=list)


@dataclass
class Page:
    url: str
    title: str
    sections: list[Section]
    content_hash: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "Page":
        sections = [
            Section(
                heading=s["heading"], level=s["level"], anchor=s["anchor"], path=s["path"],
                blocks=[Block(**b) for b in s["blocks"]],
            )
            for s in d["sections"]
        ]
        return Page(url=d["url"], title=d["title"], sections=sections, content_hash=d.get("content_hash", ""))


# ---------- clutter rules ----------

REMOVE_TAGS = ["script", "style", "noscript", "nav", "button", "form", "svg", "img", "iframe", "aside", "footer", "input"]
REMOVE_SELECTORS = [
    ".td-breadcrumbs", ".breadcrumb", ".pageinfo", ".k8s-deprecation-warning", "#pre-footer",
    "[class*=feedback]", "header.article-meta", ".td-page-meta", ".td-sidebar", ".td-sidebar-toc",
    ".td-toc", "#TableOfContents", ".text-muted.border-top", ".nav-tabs", ".edit-page-link",
    ".td-search", ".navbar", ".cookie-banner", "[role=navigation]", ".announcement", "#announcement",
]

INLINE_TAGS = {
    "a", "abbr", "b", "bdi", "cite", "code", "del", "dfn", "em", "i", "ins", "kbd", "mark", "q",
    "s", "samp", "small", "span", "strong", "sub", "sup", "time", "u", "var", "wbr", "br", "label",
}
HEADING_TAGS = {"h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}

_WS = re.compile(r"[ \t\r\f\v\n]+")


def _collapse(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _is_skippable(node) -> bool:
    return isinstance(node, (Comment, Doctype, ProcessingInstruction))


# ---------- inline rendering ----------


def inline_text(node) -> str:
    """Render inline content to plain text; inline <code> becomes `code`."""
    return _normalize_inline(_inline_raw(node))


def _normalize_inline(raw: str) -> str:
    # collapse whitespace but keep explicit <br> line breaks
    return "\n".join(_collapse(line) for line in raw.split("\n") if _collapse(line))


def _inline_raw(node) -> str:
    """Inline text with the page's own spacing kept (not yet collapsed)."""
    if isinstance(node, NavigableString):
        return "" if _is_skippable(node) else str(node)
    parts: list[str] = []

    def walk(n):
        if _is_skippable(n):
            return
        if isinstance(n, NavigableString):
            parts.append(str(n))
            return
        if not isinstance(n, Tag):
            return
        if n.name == "br":
            parts.append("\n")
            return
        if n.name == "code" and n.find_parent("pre") is None:
            t = n.get_text()
            parts.append(f"`{t}`" if t.strip() else t)
            return
        for c in n.children:
            walk(c)

    walk(node)
    return "".join(parts)


# ---------- code ----------


def _code_language(pre: Tag) -> str | None:
    code = pre.find("code")
    for el in (code, pre):
        if el is None:
            continue
        if el.get("data-lang"):
            return el["data-lang"]
        for cls in el.get("class", []) or []:
            if cls.startswith("language-"):
                return cls[len("language-"):]
    return None


def code_block(pre: Tag, caption: str | None = None) -> Block:
    # get_text() concatenates every text node inside <pre> without touching whitespace, 
    # so the code is exactly what the page shows.
    text = pre.get_text()
    if text.endswith("\n"):
        text = text[:-1] 
    return Block(type="code", text=text, language=_code_language(pre), caption=caption)


# ---------- tables ----------


def table_markdown(table: Tag) -> str:
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = [inline_text(c).replace("|", "\\|").replace("\n", " ") for c in tr.find_all(["th", "td"])]
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)


# ---------- the walker ----------


class _Builder:
    def __init__(self, title: str):
        self.title = title
        self.sections: list[Section] = [Section(heading=title, level=1, anchor="", path=[title])]
        self.stack: list[tuple[int, str]] = []  # (level, heading)
        self.inline_buf: list = []

    @property
    def cur(self) -> Section:
        return self.sections[-1]

    def add(self, block: Block) -> None:
        if block.type == "code" or block.text.strip():
            self.cur.blocks.append(block)

    def flush_inline(self) -> None:
        if not self.inline_buf:
            return
        text = _normalize_inline("".join(_inline_raw(n) for n in self.inline_buf))
        self.inline_buf = []
        if text:
            self.add(Block(type="text", text=text))

    def heading(self, tag: Tag) -> None:
        self.flush_inline()
        level = HEADING_TAGS[tag.name]
        text = _collapse(tag.get_text())
        if not text:
            return
        while self.stack and self.stack[-1][0] >= level:
            self.stack.pop()
        self.stack.append((level, text))
        path = [self.title] + [h for _, h in self.stack]
        self.sections.append(Section(heading=text, level=level, anchor=tag.get("id", "") or "", path=path))

    # -- block handlers --
    def walk_children(self, el: Tag) -> None:
        for child in el.children:
            self.walk(child)
        self.flush_inline()

    def walk(self, node) -> None:
        if _is_skippable(node):
            return
        if isinstance(node, NavigableString):
            if str(node).strip():
                self.inline_buf.append(node)
            return
        if not isinstance(node, Tag):
            return
        name = node.name
        if name in INLINE_TAGS and not node.find(["pre", "table", "ul", "ol", "div", "p"]):
            self.inline_buf.append(node)
            return
        self.flush_inline()

        classes = node.get("class", []) or []
        if name in HEADING_TAGS:
            self.heading(node)
        elif name == "h1":
            return  # page title, already captured
        elif name == "pre":
            self.add(code_block(node))
        elif "code-sample" in classes or (name == "div" and "highlight" in classes and node.find("pre")):
            self.code_sample(node)
        elif name in ("ul", "ol"):
            self.list_(node)
        elif name == "table":
            md = table_markdown(node)
            if md:
                self.add(Block(type="table", text=md))
        elif name == "div" and "alert" in classes:
            self.note(node)
        elif name == "p":
            if node.find(["pre", "table", "ul", "ol", "div", "p"]):
                self.walk_children(node)  # malformed nesting, e.g. <p><p>..</p></p>
            else:
                self.add(Block(type="text", text=inline_text(node)))
        elif name == "dl":
            lines = []
            for item in node.find_all(["dt", "dd"]):
                t = inline_text(item)
                lines.append(f"**{t}**" if item.name == "dt" else f": {t}")
            self.add(Block(type="text", text="\n".join(lines)))
        elif name == "blockquote":
            self.add(Block(type="text", text="> " + inline_text(node)))
        else:  # generic container: div, section, details, figure, ...
            self.walk_children(node)

    def code_sample(self, node: Tag) -> None:
        caption = None
        cap = node.select_one(".copy-code-icon code") or node.select_one(".copy-code-icon a")
        if cap is not None:
            caption = _collapse(cap.get_text()) or None
        for pre in node.find_all("pre"):
            self.add(code_block(pre, caption=caption))

    def note(self, node: Tag) -> None:
        label_el = node.find(class_="alert-heading") or node.find(["h4", "h5"])
        label = _collapse(label_el.get_text()) if label_el else "Note:"
        if label_el:
            label_el.extract()
        sub = _Builder(self.title)
        sub.walk_children(node)
        texts, codes = [], []
        for s in sub.sections:
            for b in s.blocks:
                (codes if b.type == "code" else texts).append(b)
        body = "\n".join(b.text for b in texts)
        self.add(Block(type="note", text=f"{label} {body}".strip()))
        for c in codes:
            self.add(c)

    def list_(self, node: Tag, depth: int = 0) -> None:
        """Render a list as markdown. Code examples inside items become separate
        code blocks (so they are never flattened or altered)."""
        lines: list[str] = []

        def flush_lines():
            if lines:
                self.add(Block(type="list", text="\n".join(lines)))
                lines.clear()

        def render_items(lst: Tag, depth: int):
            is_ol = lst.name == "ol"
            n = int(lst.get("start", 1) or 1) if is_ol else 1
            for li in lst.find_all("li", recursive=False):
                marker = f"{n}." if is_ol else "-"
                n += 1
                indent = "  " * depth
                buf: list[str] = []
                first = True

                def emit_buf():
                    nonlocal first
                    t = _collapse("".join(buf))
                    buf.clear()
                    if t:
                        lines.append(f"{indent}{marker if first else ' ' * len(marker)} {t}")
                        first = False

                for child in li.children:
                    if _is_skippable(child):
                        continue
                    if isinstance(child, NavigableString):
                        buf.append(str(child))
                    elif isinstance(child, Tag) and child.name in ("ul", "ol"):
                        emit_buf()
                        render_items(child, depth + 1)
                    elif isinstance(child, Tag) and (child.name == "pre" or child.find("pre")):
                        emit_buf()
                        if first:
                            lines.append(f"{indent}{marker}")
                            first = False
                        flush_lines()
                        if child.name == "pre":
                            self.add(code_block(child))
                        else:
                            sub = _Builder(self.title)
                            sub.walk(child)
                            sub.flush_inline()
                            for s in sub.sections:
                                for b in s.blocks:
                                    self.add(b)
                    elif isinstance(child, Tag) and child.name == "table":
                        emit_buf()
                        flush_lines()
                        self.add(Block(type="table", text=table_markdown(child)))
                    elif isinstance(child, Tag) and child.name == "div" and "alert" in (child.get("class") or []):
                        emit_buf()
                        flush_lines()
                        self.note(child)
                    elif isinstance(child, Tag) and child.name in ("p", "div", "dl", "blockquote"):
                        buf.append(" " + inline_text(child) + " ")  # block inside item: keep a gap
                    elif isinstance(child, Tag):
                        buf.append(_inline_raw(child))
                emit_buf()

        render_items(node, depth)
        flush_lines()


# ---------- public API ----------


def _content_root(soup: BeautifulSoup) -> Tag:
    for sel in (".td-content", "main [role=main]", "main", "article", "[role=main]", "body"):
        el = soup.select_one(sel)
        if el is not None:
            return el
    return soup


def compute_hash(page: Page) -> str:
    payload = json.dumps([asdict(s) for s in page.sections], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256((page.title + "\n" + payload).encode("utf-8")).hexdigest()


def clean_html(html: str, url: str) -> Page:
    soup = BeautifulSoup(html, "lxml")
    root = _content_root(soup)

    # code captions live inside .copy-code-icon which also holds an <img>/<a>;
    # strip clutter but keep code-sample containers intact
    for tag in REMOVE_TAGS:
        for el in root.find_all(tag):
            el.decompose()
    for sel in REMOVE_SELECTORS:
        for el in root.select(sel):
            el.decompose()

    h1 = root.find("h1") or soup.find("h1")
    title = _collapse(h1.get_text()) if h1 else ""
    if not title and soup.title:
        title = _collapse(soup.title.get_text()).split("|")[0].strip()
    title = title or url

    builder = _Builder(title)
    builder.walk_children(root)
    sections = [s for s in builder.sections if s.blocks]
    page = Page(url=url, title=title, sections=sections)
    page.content_hash = compute_hash(page)
    return page


def page_markdown(page: Page) -> str:
    """Human-readable rendering of a cleaned page (saved next to the JSON)."""
    out = [f"# {page.title}", f"Source: {page.url}", ""]
    for s in page.sections:
        if s.level > 1:
            out.append(f"{'#' * s.level} {s.heading}")
            out.append("")
        for b in s.blocks:
            if b.type == "code":
                if b.caption:
                    out.append(f"_{b.caption}_")
                out.append(f"```{b.language or ''}")
                out.append(b.text)
                out.append("```")
            elif b.type == "note":
                out.append("> " + b.text.replace("\n", "\n> "))
            else:
                out.append(b.text)
            out.append("")
    return "\n".join(out)
