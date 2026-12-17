"""Split documents into ~800-character chunks along headings and paragraphs, with overlap.

Why this shape: facts, briefs and pages are short structured texts. Splitting on headings/paragraphs keeps one idea
per chunk (better retrieval than fixed windows), the heading is repeated in each chunk for context, and a small
overlap (snapped to a sentence or word boundary) keeps sentences that straddle a boundary findable.
"""
from __future__ import annotations

import re

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def _sections(text: str) -> list[tuple[str, list[str]]]:
    """[(heading, paragraphs)] — markdown headings start sections; blank lines separate paragraphs."""
    sections: list[tuple[str, list[str]]] = [("", [])]
    para: list[str] = []

    def flush() -> None:
        if para:
            sections[-1][1].append(" ".join(para).strip() if all(not p.startswith("- ") for p in para)
                                   else "\n".join(para).strip())
            para.clear()

    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        m = _HEADING_RE.match(line.strip())
        if m:
            flush()
            sections.append((m.group(2).strip(), []))
            continue
        if not line.strip():
            flush()
            continue
        para.append(line.strip())
    flush()
    return [(h, ps) for h, ps in sections if ps]


def _split_long(paragraph: str, size: int) -> list[str]:
    """Split one long paragraph by sentences, then by words."""
    pieces: list[str] = []
    buf = ""
    for sent in _SENTENCE_RE.split(paragraph):
        while len(sent) > size:
            cut = sent[:size].rsplit(" ", 1)[0] or sent[:size]
            if buf:
                pieces.append(buf)
                buf = ""
            pieces.append(cut.strip())
            sent = sent[len(cut):].strip()
        if not sent:
            continue
        if buf and len(buf) + 1 + len(sent) > size:
            pieces.append(buf)
            buf = sent
        else:
            buf = f"{buf} {sent}".strip()
    if buf:
        pieces.append(buf)
    return pieces


def _tail(text: str, overlap: int) -> str:
    """Last ~overlap characters, starting at a sentence (preferred) or word boundary."""
    if overlap <= 0 or len(text) <= overlap:
        return text if overlap > 0 else ""
    window = text[-overlap:]
    m = re.search(r"(?<=[.!?])\s+", window)
    if m and m.end() < len(window) - 20:
        return window[m.end():].strip()
    space = window.find(" ")
    return window[space + 1:].strip() if space != -1 else window.strip()


def chunk_text(text: str, *, size: int = 800, overlap: int = 120) -> list[str]:
    """Chunks of about `size` characters (heading prefix included), consecutive chunks overlapping."""
    chunks: list[str] = []
    for heading, paragraphs in _sections(text or ""):
        prefix = f"{heading}\n" if heading else ""
        parts: list[str] = []
        piece = max(size - overlap - 2, size // 2)      # leave room for the overlap tail
        for p in paragraphs:
            parts.extend(_split_long(p, piece) if len(p) > size else [p])
        buf = ""
        for part in parts:
            if buf and len(buf) + 2 + len(part) > size:
                chunks.append(prefix + buf)
                tail = _tail(buf, overlap)
                buf = f"{tail}\n\n{part}" if tail and len(tail) + 2 + len(part) <= size else part
            else:
                buf = f"{buf}\n\n{part}" if buf else part
        if buf:
            chunks.append(prefix + buf)
    return [c.strip() for c in chunks if c.strip()]
