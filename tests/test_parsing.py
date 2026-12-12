"""Pure HTML parsing tests (CONTRACT.md sections 6 and 10).

Every page here is a recorded fixture in ``tests/fixtures``; nothing is fetched and
no browser is involved.
"""

from __future__ import annotations

import inspect

import pytest

from mcp_google_search import parsing
from mcp_google_search.parsing import classify_page, parse_results

from conftest import FIXTURES, read_fixture

MODERN = "serp_modern.html"
VARIANT = "serp_variant.html"
NO_RESULTS = "no_results.html"
CAPTCHA = "captcha.html"
SORRY = "sorry_captcha.html"
CONSENT = "consent.html"
AD_ONLY = "ad_only.html"
ADS_PLUS_ORGANIC = "ads_plus_organic.html"
UNKNOWN = "unknown_markup.html"
#: Captured from a real google.com SERP (see the provenance comment in the file).
LIVE = "serp_live_capture.html"

#: Organic results the modern fixture must yield, in Google's order.
MODERN_EXPECTED = [
    ("asyncio — Asynchronous I/O — Python documentation", "https://docs.python.org/3/library/asyncio.html", True),
    ("Asynchronous I/O With asyncio <in Python>", "https://realpython.com/python-async-io-guide/", True),
    ("Event loops & callbacks — MDN Web Docs", "https://developer.mozilla.org/en-US/docs/Learn/Tools_and_testing/Client-side_JavaScript_frameworks", False),
    ("Anyio — Async and sync I/O", "https://anyio.readthedocs.io/en/stable/", True),
    ("PEP 315 — Asynchronous generators", "https://peps.python.org/pep-0315/", False),
    ("Understanding uvloop & libuv", "https://blog.example.dev/understanding-uvloop", False),
]

VARIANT_EXPECTED = [
    ("JSON1 & JSONB — SQLite", "https://www.sqlite.org/json1.html", True),
    ("Working with JSON in SQLite", "https://sqlite.dev/blog/json-and-sqlite", True),
    ("SQLite JSON tricks", "https://nikhilsarnaik.github.io/sqlite-json/", False),
    ("JSON Functions — PostgreSQL 16 Documentation", "https://www.postgresql.org/docs/current/functions-json.html", True),
]

ORGANIC_PLUS_ADS_EXPECTED = [
    ("The 6 Best Espresso Machines of 2026", "https://www.wired.com/review/best-espresso-makers/", True),
    ("What is the best espresso machine under £500?", "https://www.reddit.com/r/espresso/comments/abc123/best_under_500/", True),
    ("Best espresso machines 2026 — BBC Good Food", "https://www.bbcgoodfood.com/review/best-espresso-coffee-makers", False),
]


@pytest.fixture
def html():
    def read(name: str) -> str:
        return read_fixture(name)

    return read


# ---------------------------------------------------------------------------
# classify_page
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        (MODERN, "results"),
        (VARIANT, "results"),
        (AD_ONLY, "results"),
        (ADS_PLUS_ORGANIC, "results"),
        (UNKNOWN, "results"),
        (NO_RESULTS, "no-results"),
        (CAPTCHA, "captcha"),
        (SORRY, "captcha"),
        (CONSENT, "consent"),
    ],
)
def test_classify_page_categories(html, fixture, expected):
    assert classify_page(read_fixture(fixture)) == expected


def test_classify_page_detects_a_sorry_url(html):
    assert classify_page(read_fixture(SORRY), "https://www.google.com/sorry/index?continue=https://x") == "captcha"


def test_classify_page_detects_a_consent_url(html):
    assert classify_page("<html><body>pick a country</body></html>", "https://consent.google.com/save?gl=uk") == "consent"


def test_classify_page_ignores_markers_inside_scripts():
    page = """<html><head><script>var msg = "unusual traffic";</script></head>
      <body><div class="g"><a href="https://example.test/a"><h3>Real result</h3></a></div></body></html>"""
    assert classify_page(page) == "results"


def test_classify_page_never_calls_an_empty_page_no_results():
    # "" must not look like a genuine "no results" page, or the empty list would leak.
    assert classify_page("") != "no-results"
    assert classify_page("<html><body></body></html>") != "no-results"


def test_only_the_no_results_fixture_classifies_as_no_results():
    fixtures = [MODERN, VARIANT, NO_RESULTS, CAPTCHA, SORRY, CONSENT, AD_ONLY, ADS_PLUS_ORGANIC, UNKNOWN]
    empty = [name for name in fixtures if classify_page(read_fixture(name)) == "no-results"]
    assert empty == [NO_RESULTS]


# ---------------------------------------------------------------------------
# the modern SERP
# ---------------------------------------------------------------------------
def test_modern_serp_extracts_titles_urls_and_order(html):
    results = parse_results(read_fixture(MODERN), 20)
    assert [(r["title"], r["url"]) for r in results] == [(t, u) for t, u, _ in MODERN_EXPECTED]


def test_modern_serp_snippets_present_or_empty_string(html):
    results = parse_results(read_fixture(MODERN), 20)
    assert len(results) == len(MODERN_EXPECTED)
    for result, (_title, _url, has_snippet) in zip(results, MODERN_EXPECTED):
        assert isinstance(result["snippet"], str)
        if has_snippet:
            assert result["snippet"].strip(), result["title"]
        else:
            assert result["snippet"] == "", result["title"]


def test_modern_serp_result_keys_are_exactly_title_url_snippet(html):
    for result in parse_results(read_fixture(MODERN), 20):
        assert set(result) == {"title", "url", "snippet"}
        assert all(isinstance(value, str) for value in result.values())


def test_modern_serp_snippet_text_is_unescaped_and_whitespace_collapsed(html):
    results = parse_results(read_fixture(MODERN), 20)
    snippet = results[0]["snippet"]
    assert "\n" not in snippet
    assert "  " not in snippet
    assert snippet.startswith("asyncio is a part of the Python standard library")
    assert "schedule callbacks" in snippet, "runs of whitespace must collapse to one space"


def test_modern_serp_html_entities_are_unescaped(html):
    titles = [r["title"] for r in parse_results(read_fixture(MODERN), 20)]
    assert "Event loops & callbacks — MDN Web Docs" in titles, "&amp; and &mdash; must be unescaped"
    assert "Asynchronous I/O With asyncio <in Python>" in titles, "&lt; and &gt; must be unescaped"
    assert "Understanding uvloop & libuv" in titles


def test_modern_serp_excludes_ads(html):
    results = parse_results(read_fixture(MODERN), 20)
    blob = str(results)
    for ad_marker in ("adnet.example.com", "ads.example.org", "Asyncio In Production", "Learn Python Fast"):
        assert ad_marker not in blob, f"advertising leaked into the results: {ad_marker}"


def test_modern_serp_excludes_people_also_ask_video_image_and_top_stories(html):
    titles = [r["title"] for r in parse_results(read_fixture(MODERN), 20)]
    for non_organic in (
        "What is asyncio used for?",
        "People also ask",
        "Asyncio explained in 10 minutes",
        "Videos",
        "Event loop diagram",
        "Python teams bet on async runtimes",
    ):
        assert non_organic not in titles


def test_modern_serp_excludes_google_internal_links(html):
    urls = [r["url"] for r in parse_results(read_fixture(MODERN), 20)]
    assert all("google.com" not in url for url in urls)
    assert not any("/search?" in url for url in urls)


def test_modern_serp_resolves_google_redirect_urls(html):
    urls = [r["url"] for r in parse_results(read_fixture(MODERN), 20)]
    assert "https://docs.python.org/3/library/asyncio.html" in urls


# ---------------------------------------------------------------------------
# the variant layout
# ---------------------------------------------------------------------------
def test_variant_layout_extracts_results(html):
    results = parse_results(read_fixture(VARIANT), 20)
    assert [(r["title"], r["url"]) for r in results] == [(t, u) for t, u, _ in VARIANT_EXPECTED]


def test_variant_layout_snippets(html):
    snippets = [r["snippet"] for r in parse_results(read_fixture(VARIANT), 20)]
    assert snippets[0].startswith("The JSON extension adds SQL functions")
    assert snippets[1].startswith("A practical guide to json_extract")
    assert snippets[2] == ""
    assert snippets[3].startswith("PostgreSQL supports json and jsonb")


def test_variant_layout_excludes_the_ad(html):
    blob = str(parse_results(read_fixture(VARIANT), 20))
    assert "dbtools.example.com" not in blob
    assert "SQLite Editor Pro" not in blob


def test_variant_layout_resolves_the_percent_encoded_redirect(html):
    urls = [r["url"] for r in parse_results(read_fixture(VARIANT), 20)]
    assert "https://sqlite.dev/blog/json-and-sqlite" in urls


# ---------------------------------------------------------------------------
# ads mixed with organic results
# ---------------------------------------------------------------------------
def test_ads_plus_organic_returns_only_organic_results(html):
    results = parse_results(read_fixture(ADS_PLUS_ORGANIC), 20)
    assert [(r["title"], r["url"]) for r in results] == [(t, u) for t, u, _ in ORGANIC_PLUS_ADS_EXPECTED]


def test_ads_plus_organic_excludes_ad_shopping_and_paa_blocks(html):
    blob = str(parse_results(read_fixture(ADS_PLUS_ORGANIC), 20))
    for excluded in (
        "shop.example.com",
        "shop.example.net",
        "Save 15%",
        "Sage Dual Boiler Deal",
        "Gaggia Classic Pro",
        "amazon.co.uk",
        "Do I need a PID mod?",
        "People also ask",
        "Shopping results",
    ):
        assert excluded not in blob, f"non-organic block leaked: {excluded}"


def test_ad_only_page_yields_no_organic_results_but_is_not_a_no_results_page(html):
    results = parse_results(read_fixture(AD_ONLY), 20)
    assert results == [], "an ad-only page has no organic results"
    assert classify_page(read_fixture(AD_ONLY)) == "results", (
        "an ad-only page must not be reported as 'no results'; the caller raises a markup error"
    )


# ---------------------------------------------------------------------------
# unrecognised markup and empty pages
# ---------------------------------------------------------------------------
def test_unrecognised_markup_yields_no_results_and_classifies_as_results(html):
    page = read_fixture(UNKNOWN)
    assert parse_results(page, 20) == []
    assert classify_page(page) == "results", "the caller must turn this into a markup error, never into []"


def test_empty_html_yields_no_results(html):
    assert parse_results("", 20) == []
    assert parse_results("<html><body></body></html>", 20) == []


def test_only_the_no_results_fixture_parses_to_an_empty_list_among_serp_pages(html):
    serp_pages = [MODERN, VARIANT, ADS_PLUS_ORGANIC]
    assert all(parse_results(read_fixture(name), 20) for name in serp_pages)


# ---------------------------------------------------------------------------
# limit handling
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("limit", [1, 2, 3, 5])
def test_limit_truncates_and_preserves_order(html, limit):
    results = parse_results(read_fixture(MODERN), limit)
    expected = [t for t, _u, _s in MODERN_EXPECTED][:limit]
    assert [r["title"] for r in results] == expected
    assert len(results) == limit


def test_limit_larger_than_the_page_returns_everything(html):
    assert len(parse_results(read_fixture(MODERN), 50)) == len(MODERN_EXPECTED)


@pytest.mark.parametrize("limit", [0, -1, -10])
def test_non_positive_limit_returns_nothing(html, limit):
    assert parse_results(read_fixture(MODERN), limit) == []


def test_unlimited_limit(html):
    assert len(parse_results(read_fixture(MODERN), None)) == len(MODERN_EXPECTED)


def test_invalid_limit_falls_back_to_the_default(html):
    assert len(parse_results(read_fixture(MODERN), "not-a-number")) == len(MODERN_EXPECTED)


# ---------------------------------------------------------------------------
# edge cases of the extraction rules
# ---------------------------------------------------------------------------
def test_duplicate_urls_are_reported_once():
    page = """<html><body>
      <div class="g"><a href="https://example.test/page"><h3>First</h3></a></div>
      <div class="g"><a href="https://example.test/page#:~:text=anchor"><h3>First again</h3></a></div>
    </body></html>"""
    results = parse_results(page, 10)
    assert len(results) == 1
    assert results[0]["url"] == "https://example.test/page"


def test_internal_google_links_are_skipped():
    page = """<html><body><div id="fprs">
      <a href="/search?q=python&amp;start=10">Next</a>
      <a href="https://www.google.com/preferences">Settings</a>
      <a href="https://support.google.com/websearch">Help</a>
      <a href="mailto:x@example.test">Mail</a>
      <a href="#top">Top</a>
    </div></body></html>"""
    assert parse_results(page, 10) == []


def test_page_affordance_titles_are_not_results():
    page = """<html><body>
      <div class="g"><a href="https://example.test/a"><h3>Read more</h3></a></div>
      <div class="g"><a href="https://example.test/b"><h3>Real title</h3></a></div>
    </body></html>"""
    titles = [r["title"] for r in parse_results(page, 10)]
    assert titles == ["Real title"]


def test_malformed_html_does_not_raise():
    page = '<html><body><div class="g"><a href="https://example.test/a"><h3>Broken <b>title</h3></div>'
    results = parse_results(page, 10)
    assert results and results[0]["url"] == "https://example.test/a"


def test_scripts_and_styles_cannot_inject_results():
    page = """<html><head><style>a::before{content:'x'}</style>
      <script>document.write('<a href="https://evil.example.test"><h3>Injected</h3></a>');</script>
      </head><body><div class="g"><a href="https://example.test/a"><h3>Legit</h3></a></div></body></html>"""
    titles = [r["title"] for r in parse_results(page, 10)]
    assert titles == ["Legit"]


def test_captcha_and_consent_pages_yield_no_results(html):
    assert parse_results(read_fixture(CAPTCHA), 20) == []
    assert parse_results(read_fixture(CONSENT), 20) == []


# ---------------------------------------------------------------------------
# the captured real-world SERP
# ---------------------------------------------------------------------------
#: The fixture ``serp_live_capture.html`` was captured from a real google.com
#: results page (see the provenance comment at the top of that file).  It holds the
#: organic result containers only - no scripts, styles, ads, cookies or account
#: data - so the tests below run offline and deterministically.
LIVE_FIXTURE = "serp_live_capture.html"

#: every fixture shipped in tests/fixtures
FIXTURE_NAMES = sorted(path.name for path in FIXTURES.glob("*.html"))


@pytest.fixture
def live_html() -> str:
    return read_fixture(LIVE_FIXTURE)


def test_live_capture_is_classified_as_results(live_html):
    assert classify_page(live_html) == "results"


def test_live_capture_extracts_the_python_docs_result(live_html):
    results = parse_results(live_html, 20)
    first = next(r for r in results if r["url"] == "https://docs.python.org/3/library/asyncio.html")
    assert first["title"] == "asyncio — Asynchronous I/O"
    assert first["snippet"].startswith("asyncio is a library to write concurrent code using the async/await syntax")


def test_live_capture_extracts_specific_titles_urls_and_snippets(live_html):
    results = {r["url"]: r for r in parse_results(live_html, 20)}
    expected = {
        "https://www.w3schools.com/python/ref_module_asyncio.asp": (
            "Python asyncio Module",
            "The asyncio module provides an event loop, tasks, and I/O primitives",
        ),
        "https://dev.to/imsushant12/asyncio-architecture-in-python-event-loops-tasks-and-futures-explained-4pn3": (
            "Asyncio Architecture in Python: Event Loops, Tasks, and ...",
            "Asyncio : Single thread, single process.",
        ),
        "https://www.arpalert.org/python-async.html": (
            "Python asyncio sous le capot : vraiment simple ?",
            "Il permet à Python de gérer des milliers de connexions",
        ),
        "https://www.stephane-robert.info/docs/developper/programmation/python/asyncio/": (
            "asyncio en Python : async, await et concurrence",
            "asyncio est le module standard de programmation asynchrone de Python",
        ),
    }
    for url, (title, snippet_prefix) in expected.items():
        assert url in results, f"{url} should be an organic result of this page"
        assert results[url]["title"] == title
        assert snippet_prefix in results[url]["snippet"], f"{url}: snippet text missing"


def test_live_capture_results_are_well_formed(live_html):
    results = parse_results(live_html, 20)
    assert len(results) >= 5
    for result in results:
        assert set(result) == {"title", "url", "snippet"}
        assert all(isinstance(value, str) for value in result.values())
        assert result["title"]
        assert result["url"].startswith("https://")


def test_live_capture_contains_no_google_internal_links(live_html):
    urls = [r["url"] for r in parse_results(live_html, 20)]
    assert all("google." not in url for url in urls)


def test_live_capture_respects_the_limit(live_html):
    results = parse_results(live_html, 3)
    assert len(results) == 3
    assert [r["url"] for r in results] == [r["url"] for r in parse_results(live_html, 20)][:3]


def test_live_capture_fixture_is_minimal_and_anonymised():
    text = read_fixture(LIVE_FIXTURE)
    markup = text.split("-->", 1)[1]  # the provenance comment may mention dropped things
    for forbidden in ("<script", "<style", "jsaction", "jscontroller", "jsuid", "data-ved", "ping=", "gclid"):
        assert forbidden.lower() not in markup.lower(), f"the fixture must not keep {forbidden}"
    assert "PROVENANCE" in text, "the fixture must document where it came from"


def test_live_capture_reports_every_organic_result_google_rendered(live_html):
    """Regression: a result whose URL path starts with ``/async`` must survive.

    Google rendered ``https://realpython.com/async-io-python/`` as an organic result
    on this page.  ``parsing._resolve_target_url`` used to reject *any* href whose
    path started with ``/url``, ``/imgres``, ``/intercept`` or ``/async``, so that
    third-party result was silently dropped.  Redirect unwrapping is now restricted
    to Google-hosted links.

    Google rendered ``https://realpython.com/async-io-python/`` as an organic result
    on this page, but ``parsing._resolve_target_url`` rejects *any* href whose path
    starts with ``/url``, ``/imgres``, ``/intercept`` or ``/async`` - it means to
    unwrap Google's own redirect endpoints, yet it also runs over third-party URLs.
    The result is silently dropped.
    """
    urls = [r["url"] for r in parse_results(live_html, 20)]
    assert "https://realpython.com/async-io-python/" in urls, (
        "organic result dropped: _resolve_target_url treats every path starting "
        "with '/async' as a Google redirect endpoint"
    )


def test_google_redirect_endpoint_is_unwrapped():
    """A genuine Google-hosted /url redirect still resolves to its target."""
    from mcp_google_search.parsing import _resolve_target_url

    href = "https://www.google.com/url?q=https%3A%2F%2Fexample.org%2Fpage&sa=X"
    assert _resolve_target_url(href, "https://www.google.com/") == "https://example.org/page"


def test_third_party_redirect_shaped_path_is_not_unwrapped():
    """Non-Google hosts are never treated as Google redirect endpoints."""
    from mcp_google_search.parsing import _resolve_target_url

    href = "https://example.org/url?q=https%3A%2F%2Fevil.example%2F"
    assert _resolve_target_url(href, "https://www.google.com/") == href
    assert _resolve_target_url("https://example.org/async-io-python/", "") == (
        "https://example.org/async-io-python/"
    )


# ---------------------------------------------------------------------------
# module purity
# ---------------------------------------------------------------------------
def test_parsing_module_does_not_import_playwright():
    source = inspect.getsource(parsing)
    assert "playwright" not in source, "parsing must stay importable without a browser"
    assert "import requests" not in source


def test_hand_written_fixtures_are_labelled_synthetic():
    """Every fixture that is *not* a real capture says so in its own text."""
    for name in FIXTURE_NAMES:
        text = read_fixture(name)
        if name == LIVE_FIXTURE:
            assert "PROVENANCE" in text and "SYNTHETIC" not in text.upper(), name
            continue
        assert "synthetic" in text.lower(), f"{name} is hand-written and must say so"


def test_every_fixture_parses_without_raising():
    for name in FIXTURE_NAMES:
        text = read_fixture(name)
        assert isinstance(classify_page(text), str), name
        results = parse_results(text, 20)
        assert isinstance(results, list), name
        for result in results:
            assert isinstance(result["title"], str)
            assert isinstance(result["url"], str)
            assert isinstance(result["snippet"], str)
            assert result["title"] and result["url"], name
