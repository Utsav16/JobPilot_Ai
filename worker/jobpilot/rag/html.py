"""HTML -> readable text, links and metadata (stdlib `html.parser`, no extra dependency).

Why hidden content is dropped: prompt-injection payloads on web pages are often invisible to people (display:none,
aria-hidden, zero-size text, HTML comments). A person reading the page would never see them, so the model should not
either. Visible text that contains instructions is still possible; that is handled by `<untrusted>` wrapping.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urldefrag

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_SKIP = {"script", "style", "noscript", "template", "svg", "iframe", "canvas", "object", "button", "select"}
_BLOCK = {"p", "div", "section", "article", "header", "footer", "main", "nav", "aside", "ul", "ol", "table", "tr",
          "blockquote", "pre", "dl", "dd", "dt", "figure", "figcaption", "form", "address", "details", "summary"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_HIDDEN_STYLE = ("display:none", "visibility:hidden", "font-size:0", "opacity:0", "max-height:0", "height:0px")
_HIDDEN_CLASS = re.compile(r"(?<![\w-])(hidden|d-none|is-hidden|invisible)(?![\w-])")


@dataclass
class Page:
    """Parsed page: visible text plus what research needs to navigate (links, feeds, headings)."""
    title: str = ""
    description: str = ""
    text: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)      # (absolute url, anchor text)
    headings: list[str] = field(default_factory=list)
    feeds: list[str] = field(default_factory=list)


def _is_hidden(attrs: dict[str, str | None]) -> bool:
    if "hidden" in attrs:
        return True
    if (attrs.get("aria-hidden") or "").lower() == "true":
        return True
    style = (attrs.get("style") or "").lower().replace(" ", "")
    if any(s in style for s in _HIDDEN_STYLE):
        return True
    if (attrs.get("type") or "").lower() == "hidden":
        return True
    return bool(_HIDDEN_CLASS.search(attrs.get("class") or ""))


class _Parser(HTMLParser):
    def __init__(self, base_url: str | None):
        super().__init__(convert_charrefs=True)
        self.base = base_url or ""
        self.stack: list[tuple[str, bool]] = []
        self.skip = 0
        self.out: list[str] = []
        self.page = Page()
        self._title: list[str] | None = None
        self._link: tuple[str, list[str]] | None = None
        self._heading: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): v for k, v in attrs}
        if tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            if name in ("description", "og:description") and not self.page.description:
                self.page.description = " ".join((a.get("content") or "").split())
            return
        if tag == "link":
            rel, typ = (a.get("rel") or "").lower(), (a.get("type") or "").lower()
            if "alternate" in rel and ("rss" in typ or "atom" in typ) and a.get("href"):
                self.page.feeds.append(urljoin(self.base, a["href"] or ""))
            return
        hidden = tag in _SKIP or _is_hidden(a)
        if tag not in _VOID:
            self.stack.append((tag, hidden))
            if hidden:
                self.skip += 1
        if self.skip:
            return
        if tag == "title":
            self._title = []
        elif tag == "br":
            self.out.append("\n")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in _BLOCK or tag in _HEADINGS:
            self.out.append("\n")
            if tag in _HEADINGS:
                self._heading = []
        elif tag in ("td", "th"):
            self.out.append(" ")
        if tag == "a" and a.get("href"):
            href = urldefrag(urljoin(self.base, a["href"] or ""))[0]
            self._link = (href, [])

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID or not any(t == tag for t, _ in self.stack):
            return
        while self.stack:
            t, hidden = self.stack.pop()
            if hidden:
                self.skip -= 1
            if t == tag:
                break
        if self.skip:
            return
        if tag == "title" and self._title is not None:
            self.page.title = " ".join("".join(self._title).split())
            self._title = None
        elif tag == "a" and self._link is not None:
            href, texts = self._link
            self.page.links.append((href, " ".join(" ".join(texts).split())))
            self._link = None
        elif tag in _HEADINGS and self._heading is not None:
            h = " ".join(" ".join(self._heading).split())
            if h:
                self.page.headings.append(h)
            self._heading = None
            self.out.append("\n")
        elif tag in _BLOCK or tag == "li":
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        if self._title is not None:
            self._title.append(data)
            return
        self.out.append(data)
        if self._link is not None:
            self._link[1].append(data)
        if self._heading is not None:
            self._heading.append(data)


def _clean(text: str) -> str:
    lines = []
    for line in text.splitlines():
        line = re.sub(r"[ \t\r\f\v\u00a0\u200b]+", " ", line).strip()
        if line in ("-", ""):
            if lines and lines[-1] != "":
                lines.append("")
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def parse_html(html: str, base_url: str | None = None) -> Page:
    """Parse HTML into a Page (visible text only)."""
    p = _Parser(base_url)
    try:
        p.feed(html or "")
        p.close()
    except Exception:  # malformed markup: keep what was parsed so far
        pass
    page = p.page
    page.text = _clean("".join(p.out))
    return page


def html_to_text(html: str) -> str:
    """Visible text of an HTML document (used for profile .html files and ATS-style resume checks)."""
    return parse_html(html).text
