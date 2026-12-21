"""Split an article body into alinéas and attach list items to what introduces them.

Every line is an alinéa, whether it is delimited by <p>, <div> or <br/>. Lawyers do not all count
list items when they write "troisième alinéa", so both positions are stored (`n` and `n_main`)
and the choice is left to reference resolution.
"""

import re
from collections.abc import Iterator

from lxml import etree

from legal_graph.models import Alinea

BLOCKS = {"p", "div", "br", "li", "ul", "ol", "tr", "table", "blockquote"}

# Marker patterns from the outermost list level to the innermost.
MARKERS = [
    re.compile(r"[IVX]+(?:\s(?:bis|ter|quater))?\s?(?:\.|-|–|—|°)(?=\s|-|–|—|[A-ZÀ-Ý])"),
    re.compile(r"\d+\s?°(?:\s?(?:bis|ter|quater|quinquies)\b)?|\d+[.)](?=\s)"),
    re.compile(r"[a-z]{1,2}\)"),
    re.compile(r"[-–—•](?=\s|\w)"),
]


def iter_lines(content: etree._Element) -> Iterator[str]:
    """Yield the non-empty lines of a CONTENU element, with whitespace normalised."""
    buf: list[str] = []

    def walk(el: etree._Element) -> Iterator[None]:
        # Yields wherever a line ends; text accumulates in `buf` in between.
        block = el.tag in BLOCKS
        if block:
            yield
        if isinstance(el.tag, str):  # skip the text of comments, not their tail
            buf.append(el.text or "")
            for child in el:
                yield from walk(child)
                buf.append(child.tail or "")
        if block:
            yield

    def flush() -> str:
        line = re.sub(r"\s+", " ", "".join(buf)).strip()
        buf.clear()
        return line

    for _ in walk(content):
        if line := flush():
            yield line
    if line := flush():
        yield line


def read_marker(text: str) -> tuple[int, str] | None:
    """Return (list level, marker) if the line is a list item."""
    for level, pattern in enumerate(MARKERS):
        if m := pattern.match(text):
            return level, m.group(0)
    return None


def rank(marker: str) -> int | None:
    """Position of a numbered or lettered marker in its list; None for dashes."""
    if m := re.match(r"\d+", marker):
        return int(m.group(0))
    if m := re.match(r"[a-z](?=\))", marker):
        return ord(m.group(0)) - ord("a") + 1
    return None


def split_alineas(article_id: str, content: etree._Element) -> list[Alinea]:
    out: list[Alinea] = []
    stack: list[tuple[int, Alinea]] = []  # open (level, alinéa); plain text has level -1
    # Per list level: the last item, its rank, and the stack it was attached to.
    last: dict[int, tuple[Alinea, int, list[tuple[int, Alinea]]]] = {}

    for n, text in enumerate(iter_lines(content), start=1):
        marker = read_marker(text)
        level = marker[0] if marker else -1
        r = rank(marker[1]) if level > 0 else None

        if level <= 0:
            stack = []  # plain text and "I." / "II." divisions start afresh
            if level == 0:
                last.clear()
        else:
            while stack and stack[-1][0] >= level:
                stack.pop()
            if r and level in last and out[-1].marker is None and not out[-1].text.endswith(":"):
                sibling, sibling_rank, context = last[level]
                if r > sibling_rank:
                    # Plain lines interrupted the list: they belong to the previous item.
                    stack = list(context)
                    for x in out[sibling.n :]:
                        if x.marker is None and x.parent_id is None:
                            x.parent_id = sibling.id

        alinea = Alinea(
            id=f"{article_id}#{n}",
            article_id=article_id,
            n=n,
            n_main=None,
            marker=marker[1] if marker else None,
            parent_id=stack[-1][1].id if stack else None,
            text=text,
        )
        out.append(alinea)
        if level > 0:
            last = {k: v for k, v in last.items() if k < level}
            if r:
                last[level] = (alinea, r, list(stack))
        stack.append((level, alinea))

    # Top-level alinéas are those that belong to no list ("I." divisions included).
    for n_main, x in enumerate((x for x in out if x.parent_id is None), start=1):
        x.n_main = n_main
    return out
