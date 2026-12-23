# 28. The test alert, its cron trigger and its admin card are removed once the test passed; the sending code and the email layout stay

Status: Accepted (amended 2026-12-23 by [ADR 0030](0030-marking-runs-in-the-background-and-recovers-by-itself.md), and 2026-12-24 by [ADR 0033](0033-a-quizs-taker-is-told-once-by-email-and-banner-when-marking-stops-or-an-answer-couldnt-be-marked.md): the app sends email again, and the Worker loads the templates at start). Amends [ADR 0027](0027-the-app-sends-its-own-email-and-a-test-alert-proves-it.md)
Date: 2026-12-23

Amended: the Worker has a scheduled job again, for marking written answers, and
`wrangler.jsonc` holds the cron trigger `* * * * *`. Since ADR 0033 it also sends the
alerts to a quiz's taker. Where the text below says the Worker has no scheduled job
and the list of triggers is empty, it is the record as it was decided; ADR 0030 says what exists now. The rule it gives still holds:
to remove a trigger, deploy `"crons": []`, never a configuration without `triggers`.

## Context

[ADR 0027](0027-the-app-sends-its-own-email-and-a-test-alert-proves-it.md) gave the live
Worker a `send_email` binding and had its scheduled job send one test email, once, to
show that the deployed app can send email itself. It said the cron trigger and the test
email were temporary, to be removed by a separate change once the owner confirmed the
email arrived, and that the sending code and the shared email layout would stay.

The test passed on 2026-12-23. The live Worker's scheduled job sent the email at
14:05 IST under send id `D0E5440E`. The owner confirmed that it arrived in the inbox, and
the live app's own record carries the same send id. This repository cannot show either
fact: the first is the owner's word and the second is a row in the live database.

From then on the trigger did nothing useful: 288 runs a day, each one read of one row.

## Decision

- **The test email is removed.** Its three templates (`test_alert.html`, `test_alert.txt`,
  `test_alert.subject.txt`), the function that built the message, the send id and the IST
  time it stated, and the link to the admin page.
- **The scheduled job is removed.** The Worker has no `scheduled` handler. The service
  that claimed the one send, its D1 access code and their tests are gone.
- **The cron trigger is removed by deploying an empty list.** `backend/wrangler.jsonc`
  keeps `"triggers": {"crons": []}`. Cloudflare leaves a Worker's existing triggers in
  place when a deploy's configuration has no `triggers`, so deleting the block would have
  left `*/5 * * * *` attached to a Worker with no handler, and every tick would error. The
  empty list stays in the file until a scheduled job is added again.
- **The admin page's "Email alerts" card and `GET /quiz/api/admin/test-alert` are
  removed**, with the client code, type, styles and tests that served them.
- **What stays, for the emails the app will send:**
  - the `EMAIL` binding and its one allowed sender,
    `"The Quiz Room" <quiz-alerts@akshayprabhakant.com>`;
  - `quiz_app/worker_mail.py`, the send over the binding, and `quiz_app/mail.py`: the
    sender, the `MailSend` shape and `failure_text`, which reads a refusal as
    `CODE: message`;
  - `quiz_app/mail_templates.py`, now only the Jinja environment (`env`), and the two
    templates every email shares, `layout.html` and `theme.html`, unchanged;
  - Jinja as the backend's one dependency.
- **Nothing is added for later alerts.** No placeholder template, no example email, no
  new function. `mail_templates._env` is renamed `env`, because it is now what the module
  offers and the test reads it.
- **The Worker no longer loads Jinja at start.** `entry.py` imported `mail_templates` so
  that a scheduled run would not pay for the import. Nothing in the Worker renders
  anything now, so the import is gone, and with it Jinja's share of the start time. The
  change that adds the first real email puts it back.
- **The table `scheduled_test_alert` and its one row stay in live D1, unused.** Migration
  0012 stays in the repository and this change adds no migration. Dropping the table
  deletes live data, so it is a separate decision for the owner. It would take one new
  migration, `DROP TABLE scheduled_test_alert`, applied by the normal deploy, and the
  removal of the table's line from `docs/design.md`.

## Consequences

- **The app sends no email.** No route and no job sends one. `worker_mail.py`, `mail.py`
  and `mail_templates.py` are imported by nothing in the app, only by their tests. That is
  the cost of keeping them ready, and it is deliberate.
- **The layout is tested by itself.** `backend/test/test_mail.py` renders `layout.html`
  directly, and once through a throwaway template that extends it, since no email uses it.
- **Some of the layout and the theme has no user.** The layout's rules for a card, a
  key and value row, a title and a button, and the theme's card, accent and monospace
  values, were used only by the test email. They are kept as they were, because they are
  the shared design the next email is meant to use.
- **The deploy of this change is what removes the live trigger.** Until it is deployed the
  old Worker keeps ticking, harmlessly. Whether the trigger is gone is read on Cloudflare
  (Workers, `quiz-app-backend`, Settings, Triggers), not in this repository.
- **A rollback of this change must not be deployed as it stands.** Reverting it brings
  back the `*/5 * * * *` trigger and the handler. The handler would send nothing, because
  the row is still there, but the 288 idle runs a day would return.
- **The upload is about as large as before.** Jinja is still bundled.

## Alternatives considered

- **Deleting the `triggers` block.** It reads as cleaner and leaves the live trigger
  running against a Worker with no handler.
- **Dropping the table in this change.** It is destructive and was not asked for; the row
  is also the only record in the app of the send that passed.
- **Keeping the scheduled handler as an empty function**, for later alerts. Nothing would
  call it with the trigger gone, and scaffolding for later alerts is outside what was
  asked.
- **Keeping the import of `mail_templates` at the Worker's start.** Each deploy would then
  keep showing that Jinja and the templates load in the deployed Worker. Rejected: it is
  an import nothing uses, paid at every start.
- **Keeping `new_send_id` and `ist_text` in `mail.py`.** They existed so that the test
  email and the admin card could be matched by an id and a time. With both gone nothing
  needs them, so they are removed with the test.

## Not covered

- Any alert about marking, to anyone. That work is not started and not authorised here.
- Dropping `scheduled_test_alert`.
