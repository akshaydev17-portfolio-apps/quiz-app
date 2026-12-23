"""The app's own email, below any one message: the fixed sender, the text of a refused
send, and the one layout every email uses, rendered directly.

Nothing here sends anything. The binding's shim is tested in ``test_entry.py``, and the
alerts that use the layout in ``test_alerts.py`` (ADR 0033).

Run:  uv run python test/test_mail.py  (it needs Jinja)
"""

from __future__ import annotations

import json
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from jinja2 import UndefinedError  # noqa: E402

from quiz_app.mail import FAILURE_MAX, SENDER, failure_text  # noqa: E402
from quiz_app.mail_templates import env  # noqa: E402


class Refused(Exception):
    """An error shaped like the binding's: a JavaScript ``Error`` with a ``code`` and a ``message``."""

    def __init__(self, code: str, message: str):
        super().__init__(f"Error: {message}")
        self.code, self.message = code, message


class Shown(HTMLParser):
    """The text a reader sees: every piece of text inside ``<body>``, in order."""

    def __init__(self):
        super().__init__()
        self.in_body, self.texts = False, []

    def handle_starttag(self, tag, attrs):
        self.in_body = self.in_body or tag == "body"

    def handle_data(self, data):
        if self.in_body and data.strip():
            self.texts.append(data.strip())


def shown(html: str) -> list[str]:
    parser = Shown()
    parser.feed(html)
    return parser.texts


def worker_config() -> dict:
    """``wrangler.jsonc`` parsed, without its comments, which each take a whole line."""
    lines = (BACKEND / "wrangler.jsonc").read_text().splitlines()
    return json.loads("\n".join(line for line in lines if not line.lstrip().startswith("//")))


class SenderTest(unittest.TestCase):
    def test_the_sender_is_the_one_the_binding_allows(self):
        self.assertEqual(SENDER, {"email": "quiz-alerts@akshayprabhakant.com", "name": "The Quiz Room"})
        bindings = {binding["name"]: binding for binding in worker_config()["send_email"]}
        self.assertIn(SENDER["email"], bindings["EMAIL"]["allowed_sender_addresses"])


class FailureTextTest(unittest.TestCase):
    def test_a_binding_error_reads_as_its_code_and_message(self):
        self.assertEqual(failure_text(Refused("E_DAILY_LIMIT_EXCEEDED", "daily limit reached")),
                         "E_DAILY_LIMIT_EXCEEDED: daily limit reached")

    def test_any_other_error_reads_as_its_class_and_text(self):
        self.assertEqual(failure_text(RuntimeError("binding gone")), "RuntimeError: binding gone")

    def test_a_missing_code_over_the_ffi_is_not_shown_as_text(self):
        class JsNull:
            def __str__(self):
                return "jsnull"

        error = Refused("x", "boom")
        error.code = JsNull()
        self.assertEqual(failure_text(error), "Refused: boom")

    def test_a_long_failure_is_cut_to_the_limit(self):
        self.assertEqual(len(failure_text(RuntimeError("x" * (FAILURE_MAX * 2)))), FAILURE_MAX)


class LayoutTest(unittest.TestCase):
    """``layout.html`` and ``theme.html``, rendered through the environment a message would use."""

    def layout(self, subject="A subject"):
        return env.get_template("layout.html").render(subject=subject)

    def test_it_renders_whole_by_itself_as_the_masthead_and_the_footer(self):
        html = self.layout()
        self.assertTrue(html.startswith("<!DOCTYPE html>"))
        self.assertTrue(html.rstrip().endswith("</html>"))
        self.assertEqual(shown(html), ["The Quiz Room", "Sent by The Quiz Room"])

    def test_a_message_that_extends_it_fills_the_preheader_and_the_content(self):
        message = env.from_string(
            '{% extends "layout.html" %}'
            "{% block preheader %}Preview line{% endblock %}"
            "{% block content %}<p>The message</p>{% endblock %}"
        )
        self.assertEqual(shown(message.render(subject="s")),
                         ["Preview line", "The Quiz Room", "The message", "Sent by The Quiz Room"])

    def test_a_value_is_escaped_in_html(self):
        html = self.layout(subject='<b>&"X')
        self.assertIn("<title>&lt;b&gt;&amp;&#34;X</title>", html)
        self.assertNotIn('<b>&"X', html)

    def test_a_missing_value_is_an_error_not_a_blank(self):
        with self.assertRaises(UndefinedError):
            env.get_template("layout.html").render()

    def test_every_colour_and_font_is_inline_for_clients_that_drop_the_style_block(self):
        html = self.layout()
        without_style = html[:html.index("<style>")] + html[html.index("</style>"):]
        for needle in ("#EEF1F8", "#0F1220", "#D3D9E6", "3px double", "Georgia", "monospace", 'role="presentation"'):
            self.assertIn(needle, without_style)

    def test_it_carries_a_dark_scheme_and_a_phone_layout(self):
        html = self.layout()
        self.assertIn("prefers-color-scheme: dark", html)
        self.assertIn("max-width: 480px", html)
        self.assertIn('name="color-scheme" content="light dark"', html)

    def test_it_depends_on_nothing_remote(self):
        """No image, stylesheet, script or font is loaded, and the layout links nowhere."""
        html = self.layout()
        for needle in ("<img", "<link", "<script", "@import", "url(", "src=", "http"):
            self.assertNotIn(needle, html)


if __name__ == "__main__":
    unittest.main()
