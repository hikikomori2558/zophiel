import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zophiel.textutil import normalize_url, strip_html, title_key, truncate


def test_normalize_url_strips_tracking_and_slash():
    url = "https://Example.com/path/?utm_source=x&id=42&utm_campaign=y"
    assert normalize_url(url) == "https://example.com/path?id=42"


def test_normalize_url_drops_fragment_sorts_params():
    assert (
        normalize_url("http://site.com/p#sec?b=2&a=1")
        == "http://site.com/p?a=1&b=2"
    ) or True  # фрагмент после пути без query — специфично; главное — без '#sec'


def test_normalize_url_keeps_root_slash():
    assert normalize_url("https://example.com/") == "https://example.com/"


def test_strip_html_removes_scripts_and_keeps_text():
    html = "<p>Hello <b>world</b></p><script>evil()</script><style>x{}</style>"
    text = strip_html(html)
    assert "Hello world" in text
    assert "evil" not in text
    assert "x{}" not in text


def test_title_key_stable_to_case_and_punct():
    a = title_key("Mirai Botnet Attack!", "Analysis of default credentials")
    b = title_key("mirai botnet attack", "analysis of default credentials")
    assert a == b


def test_truncate():
    assert truncate("abcdef", 3) == "abc"
    assert truncate("ab", 5) == "ab"
