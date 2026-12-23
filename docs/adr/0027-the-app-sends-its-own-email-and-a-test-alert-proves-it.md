# 27. The app sends its own email through the Worker's binding, and one test alert from its scheduled job proves it

Status: Accepted (amended 2026-12-23 by [ADR 0028](0028-the-test-alert-its-trigger-and-its-admin-panel-are-removed-and-the-sending-code-stays.md))
Date: 2026-12-23

Amended once the test passed: the test alert, its scheduled job and cron trigger, its
route and its card on the admin page are removed. The binding, the fixed sender, the
sending code and the shared email layout are kept. What follows is the record as it was
decided; ADR 0028 says what exists now.

## Context

The app is going to email people when marking a written answer needs their attention. That
work is not started and is not part of this record. Before any of it, the owner asked for one
thing to be shown: that the **live** quiz app can send an email itself. Two emails had been
received by then and neither showed it. One was sent from a laptop with the owner's own
Cloudflare login; one was sent by a throwaway Worker built to try the binding. A send from a
laptop has a login the deployed app does not have, so it says nothing about the app.

The owner asked for the send to come from the Worker's scheduled job, with nobody clicking,
because real alerts will go out that way: "keep only the automatic test". The owner also
asked that the email look like The Quiz Room, be written as a template, and not talk about
itself.

What was already in place on the Cloudflare account: the domain is onboarded for Email
Sending, and the owner's address is a verified destination. On the Workers Free plan
Cloudflare sends "only to verified destination addresses in your account"; any other
recipient needs the paid plan. The repository is public, so no receiving address may be
written in it.

The backend had no dependency, no scheduled handler and no cron trigger.

## Decision

- **The Worker sends through a `send_email` binding, `EMAIL`.** No API token and no secret:
  the binding is the credential. `quiz_app/worker_mail.py` hands it a message
  (`from`, `to`, `subject`, `html`, `text`) converted with
  `to_js(..., dict_converter=Object.fromEntries)`, and returns the `messageId` Cloudflare
  answers with. Nothing is hand-built MIME and there is no JavaScript shim.
- **The sender is fixed: `"The Quiz Room" <quiz-alerts@akshayprabhakant.com>`.** The binding
  lists it as its only `allowed_sender_addresses`, so no code path can send as anyone else.
- **No recipient is written anywhere in the repository.** The send goes to the one address
  in the `ADMIN_EMAILS` secret, read when the job runs.
- **Only the scheduled job sends. No request can.** No route sends. One admin route,
  `GET /quiz/api/admin/test-alert`, reads where the scheduled test stands; a solver gets
  the 403 and a signed-out caller the 401 that every admin route gives.
- **The admin page shows that send, read-only**, in an "Email alerts" card: its send id,
  its time in IST, and either "Accepted by Cloudflare" (never "delivered", and it says in
  words that accepted is not proof of delivery) or the exact failure text, `CODE: message`
  as the binding gave it.
- **The scheduled job sends one test alert, and never again.** `Default.scheduled` runs
  on a cron trigger. A tick first reads the single row of `scheduled_test_alert`; if there
  is one it stops. Otherwise it inserts that row, and only the tick whose insert made the
  row sends. The row is written **before** the send, so the worst case is a send whose
  outcome was never recorded, not a second email. Afterwards the tick records `accepted`
  with the message id, or `failed` with the exact text. A failure is **not retried**: it
  stays on the admin page with its time and its text. The table can hold one row only
  (`CHECK (id = 1)`), so the mark holds across ticks and across deploys.
- **A misconfiguration does not use up the one test.** If `ADMIN_EMAILS` holds no address
  or more than one, or the Worker has no binding, the tick sends nothing, claims nothing,
  and logs the reason. The admin page shows "Waiting" with the reason when it is
  `ADMIN_EMAILS`; requests are not given the binding, so the page does not report a missing
  one. The job does not guess a recipient.
- **The trigger and the test email are temporary; the sending code and the shared layout
  stay.** `*/5 * * * *` gets the test out within minutes of the deploy that adds it
  (Cloudflare says a new trigger can take up to 15 minutes to start). Once the test is
  claimed, each tick is one read of one row: no send and no error. The trigger and the test
  email are removed only after the owner confirms that the email arrived, by a separate
  later change; that change removes the trigger by deploying `"triggers": {"crons": []}`,
  since deleting the block does not remove it. What stays for later use is the sending
  code (the binding, `mail.py`, `worker_mail.py`, `mail_templates.py`) and the shared
  email layout.
- **The send carries a send id**, eight hex characters the Worker makes for it.
  The email's subject is `Test alert from your live quiz app · <send id>`. Its body is a
  heading, "Your quiz app can email you", a card with three rows ("Sent automatically by
  the scheduled job", the time in IST, the send id) and one button to the admin page. It
  says nothing about itself or about how the app is built. The admin page shows the same
  id and time, written the same way, so the email in the inbox can be matched to the send
  that made it. Only the deployed Worker has the binding, so only it produces
  this email: the local server has no binding, the tests pass a stand-in that sends
  nothing, and the binding is not marked `remote`, so `wrangler dev` sends nothing real.
- **The email is an HTML message with a plain-text alternative, rendered from Jinja
  templates** in `backend/quiz_app/templates/email`: `layout.html`, the one layout every
  email will use (the masthead with its double rule, the message, the footer);
  `test_alert.html`, `test_alert.txt` and `test_alert.subject.txt`, the test alert; and
  `theme.html`, the Classic Light and Classic Dark values restated from the site's theme
  source, since an email cannot read the site's CSS. HTML templates are autoescaped. It is
  built for mail clients, Gmail first: tables for layout, every colour and font inline,
  serif and monospace fallbacks because web fonts do not load in mail, no image, nothing
  remote. A `<style>` block adds only the phone layout and the dark scheme.
- **Jinja is the backend's first runtime dependency**, declared in `backend/pyproject.toml`.
  `quiz_app/mail_templates.py` is the only module that imports it. The Worker loads that
  module at start, because a Python Worker runs its top-level imports once at deploy and
  restores them from a snapshot. The service reaches it only when it sends, so
  `local_server.py`, which cannot send, still runs with no package installed.
- **No address is logged, and none is stored except inside a failure text.** The row holds
  the send id, times, outcome, message id and failure text. The failure text is kept exactly
  as the binding gave it, for the admin page, so it may contain the recipient's address;
  only an admin can read it. The scheduled job logs one line per send with the address
  replaced.

## Evidence

Both were run on 2026-12-23 with the deploy token CI uses, in throwaway Workers with their
own names and no public address, deleted afterwards and confirmed gone (404).

- **The binding from a Python Worker, on a cron run.** One real send from a scheduled
  invocation was accepted: `env.EMAIL.send(...)` returned
  `{messageId: "<…@akshayprabhakant.com>"}`. A second call from a sender outside
  `allowed_sender_addresses` was refused by the binding itself and sent nothing; Python saw
  a `JsException` with `code == "E_SENDER_NOT_VERIFIED"` and
  `message == "email from … not allowed"`, which is where the failure text's shape comes
  from. The deploy token deployed the binding and the trigger with no permission missing,
  and nothing needed a paid plan.
- **Jinja in the same setup, with no email binding and nothing sent.** With `jinja2` added
  to `pyproject.toml`, `uv run pywrangler deploy` bundled it, the template files were
  uploaded by Wrangler's default rules and read from disk in the Worker, and the test alert
  rendered there with a `<b>&X` value escaped in the HTML and plain in the text.

  | | Before | With Jinja |
  |---|---|---|
  | Upload (limit: 64 MiB uncompressed, no compressed limit) | 10,497.84 KiB | 13,003.94 KiB |
  | CPU of a scheduled run on a warm isolate | 3 ms, doing nothing | 26 ms, rendering one email |
  | "Worker Startup Time" over repeated deploys | 779 to 2,566 ms | 991 to 1,957 ms |

## Consequences

- **Accepted is not delivered.** The app cannot see whether a message reached the inbox.
  Only the owner, looking at the inbox for the send id, confirms that.
- **Only verified addresses, on the free plan.** If the address in `ADMIN_EMAILS` is not a
  verified destination on the Cloudflare account, the admin page gets the failure text and
  no email arrives. Emailing
  anyone else needs the paid plan and is not decided here.
- **The scheduled test is one attempt.** If it fails, or is cut off after its claim, it
  shows as "Failed" or "Started, with no outcome recorded" and is not sent again. Sending
  it again means deleting the row with a new migration, which is a decision, not a retry.
- **Each email costs about 25 ms of CPU to render.** Workers Free allows 10 ms per request
  and per scheduled run, with room for a Worker that "infrequently runs over" and
  termination only when it does so "consistently". The test alert is rendered once, in one
  scheduled run, and no request renders anything, so this is inside that allowance; every measured run ended `ok`. It would not be if the app sent email
  often, and that has to be measured again before it does.
- **The startup figure Wrangler prints cannot price Jinja.** The same code printed 779 ms
  and 2,566 ms a minute apart. Jinja's share is perhaps 200 to 400 ms. Deploys that printed
  more than the documented one second were accepted, with and without Jinja.
- **288 scheduled runs a day that do nothing**, each one read of one row, from the test
  until the later change removes the trigger. Cloudflare allows five cron triggers per
  account on the free plan; this is one of them.
- **The first deploy sends one email by itself**, within about twenty minutes, to the
  address in `ADMIN_EMAILS`.
- **Rolling back needs one extra line.** Cloudflare's documentation says a deploy whose
  configuration has no `triggers` leaves the existing triggers in place. So reverting this
  change and deploying would leave the cron trigger attached to a Worker with no
  `scheduled` handler, and each tick would error (nothing is sent and no request is
  affected). A revert must therefore deploy `"triggers": {"crons": []}`, so that no tick
  errors. The table stays, unused: the migration is one new table and touches nothing else.
- **The deploy uploads more than the app.** It sends every `.py` under `backend/`, which
  includes the development environment `uv run` creates there, the tests and the
  migrations: 8.8 of the 10.5 MiB before this change. That is why Jinja adds 2.5 MiB (it is
  uploaded three times) and not 0.6. This was so before this change and is not changed by
  it.

## Alternatives considered

- **Sending from a laptop or a script with a Cloudflare login or API token.** That is what
  the first test did. It proves the account can send, not the app, and it would put a
  sending credential somewhere the app does not have one.
- **Cloudflare's REST API or SMTP from the Worker.** Each needs a token with Email Sending
  permission stored as a secret. The binding needs none.
- **A third-party mail service.** Another account, another secret and another bill, for
  something the platform the app already runs on does free to verified addresses.
- **The older `EmailMessage` with a raw MIME string.** Cloudflare keeps it for existing
  code and recommends the structured `send()` for new code. It would mean building MIME by
  hand for an HTML message with a text alternative.
- **A scheduled test that retries until it is accepted.** A send that keeps failing would
  then try on every tick for ever, out of sight. One attempt whose failure is on the admin
  page is the honest version of "once".
- **Sending first and recording after.** If the record could not be written the next tick
  would send again, and so on: a repeating email is the one thing the owner ruled out.
- **A cron expression for one exact minute.** That is how the throwaway Worker made sure it
  could not fire twice, and it works when the minute is known. A deploy's time is not, and
  a missed minute would mean a second change just to try again.
- **A "Send test alert" button on the admin page**, with a route that sends to the
  signed-in admin. Part of the first ask, withdrawn by the owner before anything went live:
  the scheduled send is the way real alerts will go out, and it is the one to prove. A
  failed test is fixed and sent again as separate work, not from the page.
- **Keeping the trigger for later alerts.** It would save the follow-up change that removes
  it. Rejected: the accepted ask is one scheduled test email and no scaffolding for the later
  alerts, so a trigger kept for them is outside it.
- **Text built in Python with f-strings**, as the first draft was. Rejected by the owner:
  the email should look like the app, and the layout should be a template later alerts can
  reuse.
- **An email that explains itself**: that it is a test, that nothing is wrong, what the id
  is for, where it did not come from. Rejected by the owner: a real email would not say
  those things. The subject, the heading and three facts are enough.
- **Jinja templates held as strings in a Python module.** Not needed: the Worker reads the
  template files from its bundle.
- **Storing the recipient with the scheduled test's row.** It would make the admin page's
  line a little more complete, and put an address in the table on every run for no need.

## Not covered

- Any alert about marking, to anyone: its content, its triggers, who receives it, banners,
  retries. Only the test alert exists, and the layout is all that later email will reuse.
- Delivery, bounces and complaints. Cloudflare reports them elsewhere; the app does not
  read them.
- How the deploy is packaged.
