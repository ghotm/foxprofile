"""html_dom: a forgiving lxml wrapper with browser-like query semantics.

Every damaged input must come back as a queryable ``Doc`` instead of raising:
the engine parses whatever a hostile server sent.
"""

from src.services.challenge.html_dom import Doc, parse_html


def test_empty_inputs_return_an_empty_doc():
    for html in (None, "", b"", "   ", "\n\t"):
        doc = parse_html(html)
        assert isinstance(doc, Doc)
        assert doc.text() == ""
        assert doc.select("div") == []
        assert doc.has("div") is False


def test_well_formed_fragment_is_queryable():
    doc = parse_html('<div class="cf-browser-verification">checking</div>')
    assert doc.has("div.cf-browser-verification")
    assert doc.text("div.cf-browser-verification") == "checking"
    assert len(doc.select("div")) == 1
    assert doc.text() == "checking"


def test_top_level_element_of_a_document_is_selectable():
    doc = parse_html(
        "<html><head><title>Just a moment...</title></head><body><p>one</p><p>two</p></body></html>"
    )
    assert doc.text("title") == "Just a moment..."
    assert doc.has("html")
    assert doc.has("body p")
    assert len(doc.select("p")) == 2


def test_damaged_html_does_not_raise():
    for html in ("<div><span>unclosed", "\x00\x01\x02", "<html><body><p>ok</body>", "<"):
        doc = parse_html(html)
        assert isinstance(doc, Doc)
        assert doc.text() is not None


def test_non_utf8_bytes_do_not_raise():
    doc = parse_html(b"\xff\xfe\x00b\x00a\x00d\x00")
    assert isinstance(doc, Doc)
    assert doc.text() is not None
    latin = parse_html(b"<div class='x'>caf\xe9</div>")
    assert isinstance(latin, Doc)
    assert latin.has("div.x")


def test_attribute_names_are_case_insensitive():
    doc = parse_html('<input type=HIDDEN NAME=q VALUE="the query">')
    element = doc.select("input")[0]
    # lxml lowercases attribute names from HTML, as a browser's DOM does.
    assert element.get("name") == "q"
    assert doc.has("input[name=q]")
    assert doc.has('input[value="the query"]')


def test_document_over_64kb_is_parsed_without_truncation():
    rows = "".join(f"<p>row {i}</p>" for i in range(5000))
    html = f"<html><body>{rows}<div id='tail'>end</div></body></html>"
    assert len(html) > 64 * 1024
    doc = parse_html(html)
    assert doc.has("#tail")
    assert doc.text("#tail") == "end"
    assert len(doc.select("p")) == 5000


def test_script_text_is_readable():
    doc = parse_html('<script>window._cf_chl_opt = {"x": 1}</script>')
    assert "_cf_chl_opt" in doc.text("script")


def test_select_returns_a_fresh_list_and_raw_exposes_the_tree():
    doc = parse_html("<div><b>a</b><b>b</b></div>")
    first = doc.select("b")
    assert first is not doc.select("b")
    assert doc.raw is not None
    assert doc.raw.tag == "html"
    assert doc.raw.xpath(".//b") == doc.select("b")


def test_missing_selector_yields_empty_results():
    doc = parse_html("<div>only</div>")
    assert doc.select("#nope") == []
    assert doc.text("#nope") == ""
    assert doc.has("#nope") is False
