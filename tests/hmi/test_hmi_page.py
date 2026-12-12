"""Static checks on the phone page: no inline code, no external requests, no image upload path."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).parents[2] / "src/cabinguard/hmi/static"
HTML = (STATIC / "index.html").read_text()
JS = (STATIC / "app.js").read_text()
CSS = (STATIC / "style.css").read_text()


def test_html_has_no_inline_script_style_or_handlers():
    assert re.search(r"<script(?![^>]*\bsrc=)", HTML) is None
    assert "<style" not in HTML
    assert re.search(r"\son[a-z]+\s*=", HTML) is None
    assert "style=" not in HTML


@pytest.mark.parametrize("text", [HTML, JS, CSS], ids=["html", "js", "css"])
def test_no_external_origins(text):
    code = re.sub(r"(^|\s)//[^\n]*", "", text)  # comments may cite sources; URLs may not
    assert re.search(r"(https?:|wss?:)//", code) is None
    assert "@import" not in code


def test_js_never_writes_html_or_sends_pixels():
    assert "innerHTML" not in JS and "outerHTML" not in JS and "insertAdjacentHTML" not in JS
    assert "eval(" not in JS and "new Function" not in JS
    assert "toDataURL" not in JS and "toBlob" not in JS  # no image ever leaves the phone
    assert "localStorage" not in JS and "document.cookie" not in JS


def test_js_sends_only_the_schema_message_types():
    sent = set(re.findall(r'type:\s*"([a-z]+)"', JS))
    assert sent == {"hello", "ping", "ppg", "imu", "response"}


def test_first_aid_cards_cite_a_source_and_cover_every_class():
    for key in ("C1_CARDIAC", "C2_SEIZURE", "C3_UNCERTAIN"):
        assert key in JS
    assert "sja.org.uk" in JS
    assert "190" in JS


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_js_parses():
    subprocess.run(["node", "--check", str(STATIC / "app.js")], check=True)
