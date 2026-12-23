"""What the app's emails say, rendered from the Jinja templates in ``templates/email``.

The only module that needs Jinja. The Worker loads it at start (``entry.py``), so that
neither the import nor the compiling of the templates is paid inside a scheduled run; the
alert service reaches it only when it has an email to send, so the local server, which has
no email binding and never sends, runs without Jinja installed.

``env`` is the environment every email is rendered through. ``layout.html`` is the one
layout every email uses, and ``theme.html`` the colours and fonts it is drawn in; a message
is a template that extends the layout and fills its ``preheader`` and ``content`` blocks.
HTML templates are autoescaped; plain-text ones are not, since they are never read as
HTML. A name a template uses and is not given is an error, not an empty string.

The messages are the two alerts to a quiz's taker (ADR 0033), both on ``alert.html`` and
``alert.txt``: ``marking_paused`` and ``could_not_be_marked``, each an HTML message, its
plain-text alternative and its subject.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from .d1.alerts import RaisedAlert
from .mail import SENDER
from .models import COULD_NOT_BE_MARKED, MARKING_PAUSED

TEMPLATES = Path(__file__).resolve().parent / "templates" / "email"
#: Where an alert's button leads: the results of the quiz it is about.
RESULTS_URL = "https://akshayprabhakant.com/quiz/results?attempt="

env = Environment(
    loader=FileSystemLoader(str(TEMPLATES)),
    autoescape=select_autoescape(enabled_extensions=("html",), default=False),
    undefined=StrictUndefined,
    keep_trailing_newline=False,
)

#: Compiled when this module loads, which in the Worker is at start.
_ALERTS = {
    kind: {part: env.get_template(f"{name}.{suffix}")
           for part, suffix in (("subject", "subject.txt"), ("html", "html"), ("text", "txt"))}
    for kind, name in ((MARKING_PAUSED, "marking_paused"), (COULD_NOT_BE_MARKED, "could_not_be_marked"))
}


def score_text(n: float) -> str:
    """A score as the app writes one (``formatScore`` in the frontend): at most two
    decimals, trailing zeros trimmed, and a true minus sign below zero."""
    rounded = round(n * 100) / 100
    text = f"{abs(rounded):.2f}".rstrip("0").rstrip(".")
    return f"\u2212{text}" if rounded < 0 else text


def marking_alert(alert: RaisedAlert) -> dict:
    """The email of one alert, to the taker of its quiz and nobody else, as the
    ``send_email`` binding takes a message. Subject, HTML and plain text say the same: what
    happened, to how many answers, in which quiz, the score as it stands, and where the
    results are. Nothing in it is about the email itself."""
    templates = _ALERTS[alert.kind]
    values = {
        "count": alert.answers,
        "quiz": f"{alert.topic} \u00b7 {alert.quiz}",
        "quiz_name": alert.quiz,
        "score": f"{score_text(alert.score)} / {score_text(alert.max_score)}",
        "results_url": RESULTS_URL + quote(alert.attempt_id, safe=""),
    }
    subject = " ".join(templates["subject"].render(values).split())
    return {
        "from": dict(SENDER),
        "to": alert.user_email,
        "subject": subject,
        "html": templates["html"].render(values, subject=subject),
        "text": templates["text"].render(values) + "\n",
    }
