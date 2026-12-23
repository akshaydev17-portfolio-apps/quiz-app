"""Email the app sends itself: the fixed sender, the one outbound shape, a send's id.

``send(message)`` takes a message as the Workers ``send_email`` binding takes it
(``from``, ``to``, ``subject``, ``html``, ``text``) and returns the id Cloudflare gave the message it
accepted. It raises when the message is refused. The Worker's ``send`` is
``worker_mail.worker_mail`` (the binding); tests pass their own, and the local server has
none. Accepted means Cloudflare took the message, never that it reached an inbox.

What a message says is not written here: it is rendered from the Jinja templates under
``templates/email`` by ``mail_templates``, which is the only module that needs Jinja.
Only the test alert exists (ADR 0027).
"""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone

SENDER_EMAIL = "quiz-alerts@akshayprabhakant.com"
SENDER_NAME = "The Quiz Room"
#: ``from`` as the binding takes a sender with a display name.
SENDER = {"email": SENDER_EMAIL, "name": SENDER_NAME}

MailSend = Callable[[dict], Awaitable[str]]
"""``send(message)``: the accepted message's id. Raises when the message is refused."""

#: The failure text is kept whole up to this many characters, to bound what is stored.
FAILURE_MAX = 2000

#: The path a test alert took: the admin page's button, or the Worker's scheduled job.
FROM_BUTTON = "button"
FROM_SCHEDULE = "schedule"


IST = timezone(timedelta(hours=5, minutes=30), "IST")


def new_send_id() -> str:
    """An id for one send, made by the Worker: eight characters, hex, upper case. The email
    carries it in its subject and body and the admin page shows it, so the two can be matched."""
    return secrets.token_hex(4).upper()


def ist_text(at_ms: int) -> str:
    """``2026-12-23 12:10:22 IST``: how a send's time is written in an email."""
    return datetime.fromtimestamp(at_ms / 1000, IST).strftime("%Y-%m-%d %H:%M:%S IST")


def _js_text(value) -> str:
    """A value read off a JavaScript error as text, or ``""`` when it is not there: over the
    FFI a missing one can arrive as ``None`` or as a JS null or undefined."""
    text = "" if value is None else str(value)
    return "" if text in ("undefined", "null", "jsnull") else text


def failure_text(error: BaseException) -> str:
    """The exact failure of a refused send: ``CODE: message``.

    The binding throws a JavaScript ``Error`` with a ``code`` (``E_SENDER_NOT_VERIFIED``)
    and a ``message``; Python sees it as an exception carrying both. Any other exception
    reads as its class and its text.
    """
    try:
        code = _js_text(getattr(error, "code", None))
        message = _js_text(getattr(error, "message", None)) or str(error)
    except Exception:  # noqa: BLE001 - an unreadable error is still a failure to report
        code, message = "", "<unreadable error>"
    return f"{code or type(error).__name__}: {message}"[:FAILURE_MAX]
