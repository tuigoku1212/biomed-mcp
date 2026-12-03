import pytest

from biomed_mcp._text import clean, clean_lines, strip_markup, truncate


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, None), ("", None), ("   ", None), ("  a \n\t b  ", "a b")],
)
def test_clean(raw, expected):
    assert clean(raw) == expected


def test_clean_lines_keeps_line_structure():
    raw = "Inclusion:\n\n*  Age  18+\n   \n* Consent "

    assert clean_lines(raw) == "Inclusion:\n* Age 18+\n* Consent"


def test_strip_markup_decodes_entities_and_drops_tags():
    raw = "IL-6 &amp; <i>in vitro</i> &lt;i&gt;CRS&lt;/i&gt;"

    assert strip_markup(raw) == "IL-6 & in vitro CRS"
    assert strip_markup("p < 0.05 and x>1") == "p < 0.05 and x>1"


def test_truncate_leaves_short_text_alone():
    assert truncate("short", 10) == "short"
    assert truncate(None, 10) is None


def test_truncate_cuts_at_a_word_boundary_and_says_so():
    text = "alpha beta gamma delta epsilon " * 20

    result = truncate(text, 50)

    assert result.startswith("alpha beta gamma delta epsilon alpha beta gamma")
    assert result.endswith("more characters]")
    assert "… [truncated, " in result
    body = result.split(" … ")[0]
    assert len(body) <= 50
    assert not body.endswith(" ")
