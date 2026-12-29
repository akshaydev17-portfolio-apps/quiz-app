"""Cloudflare Workers (Python) entrypoint: the composition root over ``Api``.

``Default`` extends ``WorkerEntrypoint`` with ``async def fetch(self, request)``,
reading bindings from ``self.env`` and the Access identity from ``self.ctx``.
https://developers.cloudflare.com/workers/languages/python/

It also has ``async def scheduled(self, controller, env, ctx)``, which the every-minute
cron trigger in ``wrangler.jsonc`` calls with nobody signed in. All it does is one sweep of
the written answers that are due for marking (ADR 0030), followed by the alerts that are
due to their takers (ADR 0033).
https://developers.cloudflare.com/workers/runtime-apis/handlers/scheduled/

The Worker sends those alerts' emails itself through its ``send_email`` binding, ``EMAIL``,
and only where its ``OUTBOUND_MAIL`` var says ``on`` (``mail.sender_for``): the live Worker
does, the pre-prod one does not (ADR 0036).
``mail_templates`` is imported here, at start, so that loading Jinja and compiling the
templates is not paid inside the scheduled run that sends (ADR 0027).

Marking never holds up a response: a submit hands its head start to ``ctx.waitUntil``,
which keeps the invocation alive for it after the response has gone, for 30 seconds at
most (https://developers.cloudflare.com/workers/runtime-apis/context/).
"""

from __future__ import annotations

import json

from workers import Response, WorkerEntrypoint

from . import mail_templates  # noqa: F401  (loaded at start; see the module's text)
from .api import decode_body, response_headers
from .auth import CloudflareAccessIdentity, parse_emails, request_path
from .composition import build_api, settings_from
from .keycipher import MASTER_KEY_SECRET, master_key
from .mail import OUTBOUND_MAIL, sender_for


def _response(status: int, body: dict | None, extra: dict[str, str] | None = None) -> Response:
    """``extra`` holds headers beyond content-type, from ``api.response_headers``."""
    extra = extra or {}
    if status == 204 or body is None:
        # An empty string, not None: empty-string bodies are proven on Python Workers.
        # A 204 carries neither body nor content-type.
        return Response("", headers=extra or None, status=status)
    return Response(json.dumps(body), headers={"content-type": "application/json", **extra}, status=status)


def _admin_emails(env) -> frozenset[str]:
    """``ADMIN_EMAILS`` is a Worker secret; a missing one means no admins."""
    raw = getattr(env, "ADMIN_EMAILS", "")
    return parse_emails(str(raw) if raw else "")


def _setting(env, name: str) -> str | None:
    """A Worker secret or var as text, or ``None`` when it is not set. Never logged."""
    value = getattr(env, name, None)
    return str(value) if value is not None else None


def _cipher(env):
    """The key cipher under the ``KEY_ENCRYPTION_KEY`` secret, or ``None`` when that secret
    is missing or is not 32 bytes of base64: then no evaluator key can be stored or used."""
    key = master_key(_setting(env, MASTER_KEY_SECRET))
    if key is None:
        return None
    from .worker_crypto import WebCryptoCipher  # Worker-only: needs the js and pyodide modules

    return WebCryptoCipher(key)


class Default(WorkerEntrypoint):
    def _api(self, after=None):
        from .worker_http import worker_send  # Worker-only: needs the js and pyodide modules
        from .worker_mail import worker_mail  # Worker-only, for the same reason

        return build_api(
            self.env.DB,
            _admin_emails(self.env),
            cipher=_cipher(self.env),
            send=worker_send,
            settings=settings_from(lambda name: _setting(self.env, name)),
            after=after,
            mail=sender_for(_setting(self.env, OUTBOUND_MAIL), lambda: worker_mail(self.env)),
        )

    def _after_response(self):
        """How work is kept running after the response has gone: the context's
        ``waitUntil``, given the coroutine. ``None`` when there is no context to ask (never
        in the runtime), and the work then runs before the response instead.

        If the runtime will not take the work, it is dropped, not raised: the request it
        came from has done its own part, and the every-minute sweep does what the work
        would have done."""
        ctx = getattr(self, "ctx", None)
        if ctx is None:
            return None

        def hand_over(work) -> None:
            try:
                ctx.waitUntil(work)
            except Exception as e:
                work.close()
                print(json.dumps({"event": "after_response_refused", "error_class": type(e).__name__}))

        return hand_over

    async def fetch(self, request):
        method = str(request.method).upper()
        body = None
        # DELETE too: deleting a set may name the revision it read (ADR 0015).
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            body = decode_body(str(await request.text()))
        identity = await CloudflareAccessIdentity(getattr(self, "ctx", None)).identify(request)
        api = self._api(after=self._after_response())
        path = request_path(request)
        status, payload = await api.handle(method, path, body, identity)
        return _response(status, payload, response_headers(path, status))

    async def scheduled(self, controller, env=None, ctx=None):
        """One tick of the cron trigger: one sweep of the written answers that are due, then
        the alerts that are due. The runtime passes all three arguments; the bindings are
        read from ``self.env``, as in ``fetch``. Both contain their own failures, so a tick
        never ends in an error that would be retried."""
        await self._api().sweep()
