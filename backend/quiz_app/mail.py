"""Email the app sends itself: the fixed sender, the one outbound shape, a refusal's text.

``send(message)`` takes a message as the Workers ``send_email`` binding takes it
(``from``, ``to``, ``subject``, ``html``, ``text``) and returns the id Cloudflare gave the message it
accepted. It raises when the message is refused. The Worker's ``send`` is
``worker_mail.worker_mail`` (the binding); tests pass their own, and the local server has
none. Accepted means Cloudflare took the message, never that it reached an inbox.

Whether a deployment sends at all is decided here, by ``sender_for``: only a deployment whose
``OUTBOUND_MAIL`` var reads exactly ``on`` is given the binding's send. The live Worker says
so in ``wrangler.jsonc``; pre-prod says ``off`` (ADR 0036), and an alert is then raised and
shown as a banner with no email, as on the local server.

What a message says is not written here: it is rendered from the Jinja templates under
``templates/email`` through ``mail_templates``, which is the only module that needs Jinja.
The one email the app sends is the alert to a quiz's taker (``services.alerts``, ADR 0033).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

SENDER_EMAIL = "quiz-alerts@akshayprabhakant.com"
SENDER_NAME = "The Quiz Room"
#: ``from`` as the binding takes a sender with a display name.
SENDER = {"email": SENDER_EMAIL, "name": SENDER_NAME}

MailSend = Callable[[dict], Awaitable[str]]
"""``send(message)``: the accepted message's id. Raises when the message is refused."""

#: The Worker var that says whether this deployment sends email, and the one value that
#: means it does. Vars are not inherited by a wrangler environment, so a deployment that
#: does not state the var sends nothing.
OUTBOUND_MAIL = "OUTBOUND_MAIL"
MAIL_ON = "on"


def sender_for(setting: str | None, binding_send: Callable[[], MailSend | None]) -> MailSend | None:
    """The send this deployment's emails go through, or ``None`` when it sends none.

    ``setting`` is the ``OUTBOUND_MAIL`` var as read; ``binding_send`` makes the send over
    the ``send_email`` binding. It is called only when ``setting`` is exactly ``on``: a
    missing var, ``off``, or any other spelling leaves the binding untouched, whatever
    address a row of the database holds. Nothing stored can change the answer."""
    if setting != MAIL_ON:
        return None
    return binding_send()


#: The failure text is kept whole up to this many characters, to bound what is stored.
FAILURE_MAX = 2000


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
