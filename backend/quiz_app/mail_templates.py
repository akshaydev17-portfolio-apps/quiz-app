"""Where the app's emails are rendered from: the Jinja templates in ``templates/email``.

The only module that needs Jinja. Nothing in the app imports it yet, because the app sends
no email yet (ADR 0028): the local server and the Worker both run without loading Jinja.

``env`` is the environment every email is rendered through. ``layout.html`` is the one
layout every email uses, and ``theme.html`` the colours and fonts it is drawn in; a message
is a template that extends the layout and fills its ``preheader`` and ``content`` blocks.
HTML templates are autoescaped; plain-text ones are not, since they are never read as
HTML. A name a template uses and is not given is an error, not an empty string.
"""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

TEMPLATES = Path(__file__).resolve().parent / "templates" / "email"

env = Environment(
    loader=FileSystemLoader(str(TEMPLATES)),
    autoescape=select_autoescape(enabled_extensions=("html",), default=False),
    undefined=StrictUndefined,
    keep_trailing_newline=False,
)
