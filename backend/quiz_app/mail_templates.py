"""What the app's emails say, rendered from the Jinja templates in ``templates/email``.

The only module that needs Jinja. The Worker loads it at start (``entry.py``), so that
neither the import nor the compiling of the templates is paid inside a request; the
services reach it only when they send, so the local server, which has no email binding
and never sends, runs without Jinja installed.

``layout.html`` is the one layout every email uses. The test alert (ADR 0027) is the only
message: ``test_alert.html`` on that layout, ``test_alert.txt`` as its plain-text
alternative, ``test_alert.subject.txt`` as its subject. HTML templates are autoescaped;
the plain-text ones are not, since they are never read as HTML. A name a template uses
and is not given is an error, not an empty string.
"""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from .mail import SENDER, ist_text

TEMPLATES = Path(__file__).resolve().parent / "templates" / "email"
#: Where the test alert's button leads.
ADMIN_URL = "https://akshayprabhakant.com/quiz/admin"

_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES)),
    autoescape=select_autoescape(enabled_extensions=("html",), default=False),
    undefined=StrictUndefined,
    keep_trailing_newline=False,
)
#: Compiled when this module loads, which in the Worker is at start.
_TEST_ALERT = {
    "subject": _env.get_template("test_alert.subject.txt"),
    "html": _env.get_template("test_alert.html"),
    "text": _env.get_template("test_alert.txt"),
}


def test_alert(to: str, path: str, at_ms: int, send_id: str) -> dict:
    """The test alert to ``to``, as the ``send_email`` binding takes a message. Its subject
    says that the live quiz app sent it and under which ``send_id``; its HTML and its plain
    text both say how it was sent (``path``: ``mail.FROM_BUTTON`` or ``mail.FROM_SCHEDULE``),
    when (IST), and the ``send_id``.

    Only the deployed Worker sends this: it is the only place with the binding. The local
    server has none, the tests pass a stand-in that sends nothing, and the binding is not
    marked ``remote``, so ``wrangler dev`` sends nothing either."""
    values = {"path": path, "sent_at": ist_text(at_ms), "send_id": send_id, "admin_url": ADMIN_URL}
    subject = " ".join(_TEST_ALERT["subject"].render(values).split())
    return {
        "from": dict(SENDER),
        "to": to,
        "subject": subject,
        "html": _TEST_ALERT["html"].render(values, subject=subject),
        "text": _TEST_ALERT["text"].render(values) + "\n",
    }
