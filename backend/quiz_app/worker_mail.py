"""``MailSend`` over the Worker's ``send_email`` binding (``EMAIL`` in ``wrangler.jsonc``).

Worker-only: ``js`` and ``pyodide`` exist only inside the Python Workers runtime, so a
caller must import this module lazily, inside the Worker. ``entry.py`` gives it to the
alerts to a quiz's taker (``services.alerts``, ADR 0033), the one thing that sends.

The binding's ``send`` takes a JavaScript object, so the message is converted with
``to_js(..., dict_converter=Object.fromEntries)``, the conversion ``worker_http`` uses for
``fetch``. It resolves to an object whose ``messageId`` is the accepted message's id, and
throws an ``Error`` with a ``code`` and a ``message`` when the message is refused; that
exception propagates to the caller, which reads both (``mail.failure_text``). Proven on a
deployed Python Worker before this was written, and by the live Worker's one test send
(ADR 0027).
https://developers.cloudflare.com/email-service/api/send-emails/workers-api/

Nothing here logs: a message carries its recipient's address.
"""

from __future__ import annotations

from js import Object  # type: ignore[import-not-found]
from pyodide.ffi import to_js  # type: ignore[import-not-found]

from .mail import MailSend


def worker_mail(env) -> MailSend | None:
    """``MailSend`` over ``env.EMAIL``, or ``None`` when the Worker has no such binding."""
    binding = getattr(env, "EMAIL", None)
    if binding is None:
        return None

    async def send(message: dict) -> str:
        result = await binding.send(to_js(message, dict_converter=Object.fromEntries))
        return str(result.messageId)

    return send
