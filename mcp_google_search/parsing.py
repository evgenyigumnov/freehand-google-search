"""Pure HTML -> organic results parsing (CONTRACT.md sections 6 and 10).

This module must stay importable without a browser: it only uses the standard
library (:mod:`html.parser`) and never imports Playwright.

Two public functions:

* :func:`parse_results` - extract ``{"title", "url", "snippet"}`` dicts from a
  Google search results page, preserving Google's order and skipping ads and
  non-organic blocks.
* :func:`classify_page` - decide what a fetched page is: ``"results"``,
  ``"no-results"``, ``"captcha"`` or ``"consent"``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Iterable, Iterator
from urllib.parse import parse_qs, unquote, urljoin, urlparse

__all__ = [
    "PAGE_RESULTS",
    "PAGE_NO_RESULTS",
    "PAGE_CAPTCHA",
    "PAGE_CONSENT",
    "Element",
    "build_tree",
    "classify_page",
    "parse_results",
]

PAGE_RESULTS = "results"
PAGE_NO_RESULTS = "no-results"
PAGE_CAPTCHA = "captcha"
PAGE_CONSENT = "consent"

_VOID_TAGS = frozenset(
    {
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr",
    }
)
_SKIPPED_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})

# --- page level markers -----------------------------------------------------

_CAPTCHA_MARKERS = (
    "unusual traffic",
    "why was this request blocked",
    "checking your browser",
    "enable javascript and cookies to continue",
    "detected unusual traffic",
    "g.co/recaptcha",
    "recaptcha",
    "captcha",
    "i'm not a robot",
    "not a robot",
)
_CONSENT_MARKERS = (
    "consent.google.com",
    "before you continue",
    "accept all",
    "cookies and privacy",
    "about this page",  # too generic on its own; guarded by _looks_like_consent
)
_CONSENT_STRONG = (
    "consent.google.com",
    "before you continue",
    "accept all",
)
_NO_RESULTS_MARKERS = (
    "did not match any documents",
    "didn't match any documents",
    "no results found",
    "no results for",
    "we found no results",
    "nothing found",
    "your search - ",
)

# --- result block classification -------------------------------------------

#: Class tokens that mark a block as *not* an organic web result.
_NON_ORGANIC_CLASS_TOKENS = frozenset(
    {
        # advertising
        "ads", "ad", "u4v5N", "ua551b", "tj5dSb", "adzn5",
        # "people also ask" / related questions
        "glpkzd", "rkjpg", "w2j8sf", "kq23Gd",
        # video / image / news carousels
        "isv-r", "ajtoIf", "l7x2ib", "xpdopen", "gslt", "yr1vzb", "d6lc0d",
        # shopping / maps / misc carousels
        "shrapnel", "JHWKdd", "eCjdMf", "gsu73c",
    }
)
_NON_ORGANIC_IDS = frozenset({"ads", "tads", "botads", "ad"})
#: Exact labels that mark a block as advertising.
_AD_LABELS = frozenset({"sponsored", "ad", "ads", "sponsored: ad", "sponsor"})
#: Short headings that introduce a non-organic section.
_NON_ORGANIC_HEADINGS = (
    "people also ask",
    "related questions",
    "videos",
    "image results",
    "top stories",
    "shopping results",
    "searches related to",
    "people who searched for",
)
_MAX_HEADING_LEN = 40
#: Link captions that are page affordances rather than results.
_AFFORDANCE_TITLES = frozenset(
    {
        "read more", "see more", "show more", "view all", "see all", "more",
        "more info", "learn more", "full story", "all results", "next",
    }
)
#: Containers whose text spans the whole page and is therefore meaningless here.
_LAYOUT_TAGS = frozenset({"#document", "html", "body"})

_SNIPPET_CLASS_TOKENS = frozenset(
    {"vwiC3b".lower(), "iszvec", "acoPre".lower(), "lylred", "h309p".lower(), "l97dzf", "m3l7fd"}
)
_SNIPPET_ATTRS = ("data-sncf", "yfL2d", "s", "st", "line-clamp")

_URL_REDIRECT_PREFIXES = ("/url?", "/url?", "/imgres?", "/intercept?")
_INTERNAL_HOST_SUFFIXES = ("google.com", "google.co.uk", "gstatic.com", "googleusercontent.com", "youtube.com", "youtube-nocookie.com")


@dataclass
class Element:
    """A very small, tolerant DOM node.

    Text and child elements live in one ordered list (:attr:`content`) so that
    ``Example <b>Alpha</b> Page`` reconstructs in the right order.

    Attributes:
        tag: Lower-cased tag name; the synthetic root uses ``"#document"``.
        attrs: Attributes with lower-cased names and ``""`` for valueless ones.
        parent: Enclosing element, or ``None`` for the root.
        content: Child elements and raw text runs, in document order.
    """

    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    parent: "Element | None" = None
    content: list["Element | str"] = field(default_factory=list)

    # -- traversal helpers ---------------------------------------------------
    def iter_elements(self) -> Iterator["Element"]:
        """Yield this element and all descendants in document order."""
        yield self
        for child in self.children:
            yield from child.iter_elements()

    def ancestors(self) -> Iterator["Element"]:
        """Yield parent, grand-parent, ... up to the root."""
        node = self.parent
        while node is not None:
            yield node
            node = node.parent

    @property
    def children(self) -> list["Element"]:
        """Child elements only, in document order."""
        return [item for item in self.content if isinstance(item, Element)]

    def find_all(self, tag: str) -> list["Element"]:
        """Return every descendant element with the given tag name."""
        return [el for el in self.iter_elements() if el.tag == tag]

    def find(self, tag: str) -> "Element | None":
        """Return the first descendant element with the given tag name."""
        for el in self.iter_elements():
            if el.tag == tag:
                return el
        return None

    # -- text helpers --------------------------------------------------------
    @property
    def class_tokens(self) -> set[str]:
        return {token.lower() for token in self.attrs.get("class", "").split()}

    @property
    def aria_label(self) -> str:
        return (self.attrs.get("aria-label") or "").strip().lower()

    def text(self, separator: str = " ") -> str:
        """Return the collapsed, whitespace-normalised text of the subtree."""
        chunks: list[str] = []
        for item in self.content:
            if isinstance(item, str):
                chunks.append(item)
            else:
                child_text = item.text(separator)
                if child_text:
                    chunks.append(child_text)
        return collapse_ws(separator.join(chunks))

    def direct_text(self) -> str:
        """Return the collapsed text owned directly by this element."""
        return collapse_ws(" ".join(item for item in self.content if isinstance(item, str)))


class _TreeBuilder(HTMLParser):
    """Build an :class:`Element` tree, tolerating malformed HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Element("#document")
        self._stack: list[Element] = [self.root]
        self._skipping = 0

    def _current(self) -> Element:
        return self._stack[-1]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self._skipping:
            if tag in _SKIPPED_TAGS:
                self._skipping += 1
            return
        if tag in _SKIPPED_TAGS:
            self._skipping = 1
            return
        element = Element(
            tag,
            {
                (name or "").lower(): ("" if value is None else value)
                for name, value in attrs
            },
        )
        element.parent = self._current()
        element.parent.content.append(element)
        if tag not in _VOID_TAGS:
            self._stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self._skipping or tag in _SKIPPED_TAGS:
            return
        element = Element(
            tag,
            {
                (name or "").lower(): ("" if value is None else value)
                for name, value in attrs
            },
        )
        element.parent = self._current()
        element.parent.content.append(element)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._skipping:
            if tag in _SKIPPED_TAGS:
                self._skipping -= 1
            return
        # Close the nearest matching open element; ignore stray end tags.
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if self._skipping or not data:
            return
        self._current().content.append(data)

    def handle_comment(self, data: str) -> None:  # noqa: D102 - comments carry no text
        return

    def error(self, message: str) -> None:  # pragma: no cover - py<3.10 compat
        pass


def collapse_ws(text: str) -> str:
    """Collapse all whitespace runs to single spaces and strip the ends."""
    return re.sub(r"\s+", " ", text or "").strip()


def build_tree(html: str) -> Element:
    """Parse ``html`` into an :class:`Element` tree rooted at ``#document``."""
    builder = _TreeBuilder()
    try:
        builder.feed(html or "")
        builder.close()
    except Exception:  # pragma: no cover - HTMLParser is very tolerant
        # A broken tree is still better than no tree at all.
        return builder.root
    return builder.root


# --- page classification ----------------------------------------------------


def _has_marker(haystack: str, markers: Iterable[str]) -> str | None:
    for marker in markers:
        if marker in haystack:
            return marker
    return None


def classify_page(html: str, url: str = "") -> str:
    """Classify a fetched page as results / no-results / captcha / consent.

    Args:
        html: Raw page source.
        url: Final URL after redirects (used for consent and CAPTCHA detection).

    Returns:
        One of :data:`PAGE_RESULTS`, :data:`PAGE_NO_RESULTS`,
        :data:`PAGE_CAPTCHA` or :data:`PAGE_CONSENT`.
    """
    html = html or ""
    lowered_url = (url or "").lower()
    # Text of the visible document only: markers inside <script> are noise.
    visible = collapse_ws(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html)))
    haystack = visible.lower()
    plain = html.lower()

    if "consent.google.com" in lowered_url or "consent.google." in lowered_url:
        return PAGE_CONSENT
    if "/sorry/" in lowered_url or "sorry/index" in lowered_url or "google.com/sorry" in plain:
        return PAGE_CAPTCHA

    if _has_marker(haystack, _CONSENT_STRONG):
        return PAGE_CONSENT
    if "accept all" in haystack and ("cookies" in haystack or "privacy" in haystack):
        return PAGE_CONSENT

    if _has_marker(haystack, _CAPTCHA_MARKERS):
        return PAGE_CAPTCHA

    if _has_marker(haystack, _NO_RESULTS_MARKERS):
        return PAGE_NO_RESULTS

    return PAGE_RESULTS


# --- URL helpers ------------------------------------------------------------


def _resolve_target_url(href: str, base_url: str) -> str | None:
    """Turn a Google result ``href`` into the target URL, or ``None`` to skip."""
    if not href:
        return None
    href = href.strip()
    if not href or href.startswith("#") or href.lower().startswith(("javascript:", "mailto:", "tel:", "data:")):
        return None

    parsed = urlparse(href)
    path = (parsed.path or "").lower()
    query = parsed.query or ""
    host = (parsed.hostname or "").lower()

    # Only Google-hosted links are redirect endpoints.  A third-party URL whose
    # path happens to start with ``/url`` or ``/async`` (for example
    # ``https://realpython.com/async-io-python/``) is a real target and must
    # survive untouched.
    is_google_link = (not host) or any(
        host == suffix or host.endswith("." + suffix) for suffix in _INTERNAL_HOST_SUFFIXES
    )

    if is_google_link and path.startswith(("/url", "/imgres", "/intercept", "/async")):
        params = parse_qs(query)
        for key in ("q", "url", "adurl", "imgurl"):
            values = params.get(key)
            if values and values[0]:
                href = unquote(values[0])
                parsed = urlparse(href)
                path = (parsed.path or "").lower()
                query = parsed.query or ""
                break
        else:
            return None

    if not parsed.scheme:
        # Relative link: only meaningful if it points off Google.
        return None

    host = (parsed.hostname or "").lower()
    if not host:
        return None
    if any(host == suffix or host.endswith("." + suffix) for suffix in _INTERNAL_HOST_SUFFIXES):
        return None
    if path in ("/search", "/intl", "/accounts", "/preferences", "/setprefs", "/advanced_page"):
        return None
    return urljoin(base_url, href) if base_url else href


def _dedupe_key(url: str) -> str:
    """URL identity for de-duplication, ignoring the fragment.

    Google adds ``#:~:text=...`` text fragments to "read more" style links that
    point at a page already reported, so the fragment must not make them look
    distinct.
    """
    without_fragment = url.split("#", 1)[0]
    return without_fragment.rstrip("/").lower()


def _is_internal_link(href: str) -> bool:
    try:
        host = (urlparse(href).hostname or "").lower()
    except ValueError:
        return True
    return any(host == suffix or host.endswith("." + suffix) for suffix in _INTERNAL_HOST_SUFFIXES)


# --- result extraction ------------------------------------------------------


#: Attributes marking a container that holds exactly one search result.  Google
#: ships several markup generations, so all of them are recognised: the classic
#: ``div.g``, the ``data-sokoban-container`` layout and the current ``data-rpos``
#: one.
_RESULT_BLOCK_ATTRS = ("data-sokoban-container", "data-rpos", "data-vpos")
#: Class tokens marking a container that holds exactly one search result.
_RESULT_BLOCK_CLASSES = frozenset({"g", "g-blk", "gmc", "a6k0a"})


def _looks_like_result_block(element: Element) -> bool:
    """True for containers that hold a single search result."""
    if element.tag != "div":
        return False
    if any(attr in element.attrs for attr in _RESULT_BLOCK_ATTRS):
        return True
    return bool(element.class_tokens & _RESULT_BLOCK_CLASSES)


def _has_non_organic_marks(element: Element) -> bool:
    """Precise per-element marks: id, class tokens and aria label."""
    if element.attrs.get("id", "").lower() in _NON_ORGANIC_IDS:
        return True
    if element.class_tokens & _NON_ORGANIC_CLASS_TOKENS:
        return True
    label = element.aria_label
    return label.startswith(
        (
            "ads", "ad ", "ad:", "sponsored", "video results", "image results",
            "news results", "shopping results", "people also ask",
            "related questions", "top stories",
        )
    )


def _has_non_organic_content(element: Element) -> bool:
    """Content-level marks inside one result block.

    Only ever called on a single block, never on a page-wide ancestor: a
    "Sponsored" caption or a section heading such as "People also ask" belongs
    to that block, and scanning a large container would exclude the whole page.
    """
    for child in element.iter_elements():
        if child.direct_text().lower() in _AD_LABELS:
            return True
    # Section headings are not links; result titles are.
    for child in element.iter_elements():
        if child.tag not in {"h2", "h3"} or child.find("a") is not None:
            continue
        if any(anc.tag == "a" for anc in child.ancestors()):
            continue
        text = collapse_ws(child.text()).lower()
        if text and len(text) <= _MAX_HEADING_LEN and text.startswith(_NON_ORGANIC_HEADINGS):
            return True
    return False


def _heading_anchor_count(element: Element) -> int:
    """Number of heading-bearing links inside ``element`` (specificity probe)."""
    count = 0
    for anchor in element.iter_elements():
        if anchor.tag == "a" and _heading_of(anchor) is not None:
            count += 1
    return count


def _heading_anchor_count(element: Element) -> int:
    """Number of heading-bearing links inside ``element`` (specificity probe)."""
    count = 0
    for anchor in element.iter_elements():
        if anchor.tag == "a" and _heading_of(anchor) is not None:
            count += 1
    return count


def _is_excluded(element: Element) -> bool:
    """Return True when a result anchor is an ad or a non-organic block item.

    Two deliberately scoped passes, so a single stray mark cannot exclude a
    whole page of results:

    1. *Marks* (id, class token, aria label) - checked on the anchor and on the
       wrappers around it, including above the result block.
    2. *Content* (a standalone "Sponsored" caption, a section heading such as
       "People also ask") - only checked on the tight wrappers that hold a
       single result.  As soon as a wrapper holds several results it is page
       layout, and its text says nothing about any one of them.
    """
    if _has_non_organic_marks(element):
        return True

    block = _block_for(element) if element.tag == "a" else element

    # Content pass: tight, single-result wrappers around the anchor only.
    node: Element | None = element.parent
    depth = 0
    while node is not None and depth < 6:
        if _has_non_organic_marks(node):
            return True
        if node.tag in _LAYOUT_TAGS or _heading_anchor_count(node) > 1:
            break  # page layout container: its text is not about one result
        if _has_non_organic_content(node):
            return True
        node = node.parent
        depth += 1

    # Marks pass: bounded walk above the block (ad slots, carousels).
    node = block.parent if block is not element else element.parent
    depth = 0
    while node is not None and depth < 5:
        if _has_non_organic_marks(node):
            return True
        node = node.parent
        depth += 1
    return False


def _title_of(anchor: Element) -> str:
    heading = None
    for tag in ("h3", "h2", "h1"):
        heading = anchor.find(tag)
        if heading is not None:
            break
    if heading is not None:
        title = collapse_ws(heading.text())
        if title:
            return title
    return collapse_ws(anchor.text())


def _snippet_of(block: Element, title: str) -> str:
    """Find the best-effort snippet for a result block, else ``""``."""
    candidates: list[str] = []
    for element in block.iter_elements():
        tokens = element.class_tokens
        if tokens & _SNIPPET_CLASS_TOKENS:
            candidates.append(collapse_ws(element.text()))
            continue
        if any(attr in element.attrs for attr in ("data-sncf", "yfL2d", "line-clamp")):
            candidates.append(collapse_ws(element.text()))
    candidates = [text for text in candidates if text and text.lower() != title.lower()]
    if candidates:
        # Prefer the longest known snippet: short ones are usually metadata.
        return max(candidates, key=len)

    # Fallback: the longest free text block that is not the title or a citation.
    best = ""
    for element in block.iter_elements():
        if element.tag not in {"div", "span", "p"}:
            continue
        text = element.direct_text()
        if len(text) < 40 or text.lower() == title.lower():
            continue
        if "›" in text or text.count("...") > 2:
            continue
        if len(text) > len(best):
            best = text
    return best


def _block_for(anchor: Element) -> Element:
    """Nearest recognised result block around ``anchor``, else its parent."""
    node = anchor.parent
    depth = 0
    while node is not None and depth < 10:
        if _looks_like_result_block(node):
            return node
        node = node.parent
        depth += 1
    return anchor.parent or anchor


def _snippet_scope(anchor: Element, block: Element) -> Element:
    """Element whose text is the best snippet source for ``anchor``.

    For a recognised result block that is the block itself, because the snippet
    usually lives in a sibling of the title anchor.  For unrecognised markup we
    walk up from the anchor to the nearest wrapper holding a single heading,
    which keeps citations and sibling results out of the snippet.
    """
    if _looks_like_result_block(block):
        return block
    node = anchor.parent
    depth = 0
    while node is not None and node is not block and depth < 8:
        if node.tag == "div" and len(node.find_all("h3")) == 1:
            return node
        node = node.parent
        depth += 1
    return block


def _heading_of(anchor: Element) -> Element | None:
    """First heading inside ``anchor`` (h3 preferred, then h2/h1)."""
    for tag in ("h3", "h2", "h1"):
        heading = anchor.find(tag)
        if heading is not None:
            return heading
    return None


def _collect(html: str, limit: int | None) -> list[dict[str, str]]:
    """Walk result anchors in document order and build the result list."""
    root = build_tree(html)
    results: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    for anchor in root.iter_elements():
        if limit is not None and len(results) >= limit:
            break
        if anchor.tag != "a":
            continue
        href = (anchor.attrs.get("href") or "").strip()
        if not href or href.startswith("#"):
            continue
        heading = _heading_of(anchor)
        if heading is None:
            # Some layouts wrap the heading and the link separately.
            if anchor.find("img") is None and len(collapse_ws(anchor.text())) > 120:
                continue
        url = _resolve_target_url(href, "")
        if not url:
            continue
        key = _dedupe_key(url)
        if key in seen_urls:
            continue
        block = _block_for(anchor)
        if _is_excluded(anchor):
            continue
        title = collapse_ws(_heading_of(anchor).text()) if heading is not None else collapse_ws(anchor.text())
        if not title or title.lower() in _AFFORDANCE_TITLES:
            continue
        seen_urls.add(key)
        results.append(
            {
                "title": title,
                "url": url,
                "snippet": _snippet_of(_snippet_scope(anchor, block), title),
            }
        )
    return results


def parse_results(html: str, limit: int | None = 10) -> list[dict[str, str]]:
    """Parse a Google search results page into organic results.

    Args:
        html: Raw page source.
        limit: Maximum number of results to return; ``None`` means unlimited.
            Values ``<= 0`` produce an empty list.

    Returns:
        A list of ``{"title": str, "url": str, "snippet": str}`` dicts in
        Google's order, with ads, "people also ask", video/image and news
        carousels removed.  An empty list means "no organic results found";
        callers decide whether that is a genuinely empty result set or
        unrecognised markup (see :func:`classify_page`).
    """
    if limit is not None:
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 10
        if limit <= 0:
            return []
    return _collect(html or "", limit)
