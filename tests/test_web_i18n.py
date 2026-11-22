"""Regression tests for the web panel's I18N dictionary (src/web/index.html).

The panel is a single static file with no build step, so these tests parse the
``I18N`` object as text and check the invariants that keep the panel working:
same keys in every language, no leftover ``vi`` block, non-empty values, no
Vietnamese characters in the Chinese copy, matching ``{placeholder}`` sets and
a Chinese default language.
"""

import pathlib
import re

HTML = (pathlib.Path(__file__).resolve().parents[1] / "src" / "web" / "index.html").read_text(encoding="utf-8")

PLACEHOLDER = re.compile(r"\{(\w+)\}")

# Vietnamese-specific characters: the Latin extended letters (with diacritics)
# and dotted d used in written Vietnamese. Simplified Chinese never uses them.
VIETNAMESE_CHARS = (
    "ạảấầẩẫậắằẳẵặ"
    "ẹẻẽếềểễệ"
    "ỉịíìĩ"
    "ọỏốồổỗộớờởỡợ"
    "ụủứừửữựúùũ"
    "ỳỵỷỹ"
    "ạàáãảâă"
    "đĐ"
    "ơƠ"
    "ưƯ"
)


def _parse_i18n():
    """Return {lang: {key: value}} from the I18N object literal in index.html."""
    match = re.search(r"const I18N = \{\n(.*?)\n\};", HTML, re.S)
    assert match, "I18N object not found in src/web/index.html"
    languages = {}
    for block in re.finditer(r"^  (\w+): \{\n(.*?)\n  \},?", match.group(1), flags=re.S | re.M):
        lang, body = block.group(1), block.group(2)
        strings = {}
        for pair in re.finditer(r'(\w+):\s*"((?:[^"\\]|\\.)*)"', body):
            strings[pair.group(1)] = pair.group(2)
        assert strings, f"no strings parsed for language {lang!r}"
        languages[lang] = strings
    assert languages, "I18N object contains no language blocks"
    return languages


def test_language_blocks_exist():
    languages = _parse_i18n()
    assert "zh" in languages
    assert "en" in languages


def test_zh_and_en_have_the_same_keys():
    languages = _parse_i18n()
    assert set(languages["zh"]) == set(languages["en"])


def test_no_vietnamese_language_block_or_button():
    assert not re.search(r"^  vi: \{", HTML, re.M), "a vi: language block is still present"
    assert 'data-lang="vi"' not in HTML, 'a data-lang="vi" button is still present'


def test_zh_values_are_non_empty():
    for key, value in _parse_i18n()["zh"].items():
        assert value.strip(), f"zh.{key} is empty"


def test_zh_values_contain_no_vietnamese_characters():
    for key, value in _parse_i18n()["zh"].items():
        offenders = sorted({ch for ch in value if ch in VIETNAMESE_CHARS})
        assert not offenders, f"zh.{key} contains Vietnamese characters: {offenders}"


def test_placeholders_match_between_zh_and_en():
    languages = _parse_i18n()
    for key, en_value in languages["en"].items():
        en_set = set(PLACEHOLDER.findall(en_value))
        zh_set = set(PLACEHOLDER.findall(languages["zh"][key]))
        assert zh_set == en_set, f"placeholder mismatch for {key}: zh={sorted(zh_set)} en={sorted(en_set)}"


def test_default_language_is_zh():
    assert re.search(r'let lang = store\.get\("foxprofile\.lang"\) \|\| "zh";', HTML), (
        "the panel's default language is no longer zh"
    )
