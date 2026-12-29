# 33. A quiz's taker is told once, by email and by a banner, when marking stops or an answer couldn't be marked

Status: Accepted (amended 2026-12-30 by [ADR 0036](0036-pre-prod-and-release.md): the email is sent only where the Worker's `OUTBOUND_MAIL` var says `on`). Amends [ADR 0028](0028-the-test-alert-its-trigger-and-its-admin-panel-are-removed-and-the-sending-code-stays.md) (the app sends email again, and the Worker loads the email templates at start again) and [ADR 0030](0030-marking-runs-in-the-background-and-recovers-by-itself.md) (a scheduled run with nothing to do is two database reads, not one, and the worst-case run leaves 2 spare subrequests of 50, not 7)
Date: 2026-12-24

## Context

This is item 5, the last, of the owner's plan for AI marking. Items 1 to 4 are live
([ADR 0029](0029-a-written-answer-is-marked-by-its-own-call-at-most-five-at-a-time-per-model-endpoint.md),
[ADR 0030](0030-marking-runs-in-the-background-and-recovers-by-itself.md),
[ADR 0031](0031-a-written-answer-without-a-mark-says-which-of-five-statuses-it-is-in.md),
[ADR 0032](0032-an-answer-that-couldnt-be-marked-can-be-set-to-be-marked-again.md)).
After them, a taker whose written answers are not marked finds that out only by opening
the results page. Marking can stand still for hours (a provider outage, a reached limit,
no evaluator set up), and an answer can end as "couldn't be marked". Nobody is told.

The app can already send its own email
([ADR 0027](0027-the-app-sends-its-own-email-and-a-test-alert-proves-it.md)): the Worker's
`send_email` binding, the sender `"The Quiz Room" <quiz-alerts@akshayprabhakant.com>`, and
a shared Jinja layout with a plain-text alternative. ADR 0028 removed the one test email
and kept that code.

What the owner asked for:

- When marking of a submitted quiz is paused, or an answer in it ends "couldn't be
  marked", that quiz's taker gets one email and an in-app banner. Never the admin or
  another taker.
- One email per quiz per kind of problem, never repeated for the same problem: safe against
  two runs at once, a run that is cut off, and answers failing one after another.
  Combining several quizzes into one email is
  [issue 41](https://github.com/akshaydev17-portfolio-apps/quiz-app/issues/41), not this.
- The email text for "paused" was approved beforehand. Emails never talk about
  themselves: no test wording, ids or notes. The button opens that attempt's results.
- A failure that clears by itself within minutes must send no email.
- The banner says the same thing, links to the results, can be dismissed, and goes away
  by itself once the problem is over.
- A failed email never blocks or delays marking, and never causes a second AI call.
- No email for problems that were over before this went live. The schema change is
  additive only.

The owner decided the open points on 2026-12-23 from a written proposal: the words of the
second email, both subjects and both banners; "limit reached" and "not set up" count as
"paused"; the wait is 15 minutes; a failed send is not repeated; a quiz finished before
this went live never alerts; a quiz's own results page does not show that quiz's banner;
and there is no unsubscribe link.

## Decision

### Two kinds of alert, each once per quiz

An alert is about one quiz (one attempt) and one kind of problem:

| Kind | The quiz has | Stored as |
|---|---|---|
| `paused` | an answer still to be marked that is waiting because marking as a whole has stopped | an `awaiting` mark, `failed_at` empty, `next_try_at` in the future, and either a stored `reason` that reads as "Marking paused", "Marking limit reached" or "AI marking not set up" (ADR 0031), or any model endpoint paused right now (`evaluation_endpoints.paused_until`) |
| `could_not_be_marked` | an answer the evaluator gave up on | a mark with `failed_at` set |

The second half of "paused" covers the one answer whose own call failed and caused the
pause: its stored reason is its own ("provider error"), and its results page still reads
"Marking paused". It is an approximation: it asks whether *any* endpoint is paused, not
the one that answer would use. With one evaluator set up the two are the same. With
several, a quiz could count as paused for an alert while its page says "Being marked";
it would still have to stand for the full wait.

"Limit reached" and "not set up" are the same alert as "paused", with the same words. For
the taker all three are one fact: the answers are saved, they are not marked, there is
nothing to do, and they will be marked without the taker. One kind also keeps the ceiling
simple: a quiz gets at most two emails, ever.

### The once-only record

Migration `0016_marking_alerts.sql` adds two tables and one index, and changes nothing
that exists.

- `marking_alerts`, primary key `(attempt_id, kind)`: `noticed_at`, `seen_at`,
  `raised_at`, `claim`, `mail` (`accepted`, `failed`, `none` or NULL), `mail_at`,
  `message_id`, `failure`, `dismissed_at`.
- `marking_alert_start`: one row, `finished_after`.

Each scheduled run, after its marking has ended, does this (`services/alerts.py`,
`d1/alerts.py`):

1. **One read**: is there a row not yet raised, or a quiz whose problem stands and has no
   row? If not, the run ends here.
2. **One transaction** (a D1 batch):
   - note every quiz whose problem stands now (`INSERT … ON CONFLICT DO UPDATE SET seen_at`);
   - forget rows not yet raised that have not been seen for 5 minutes: the problem went
     away by itself, and nobody is told;
   - **claim**: one `UPDATE` sets `raised_at` and this run's own token on rows that are
     not raised, were seen by this very transaction, and have waited long enough;
   - read back the rows that carry this run's token.
3. **Send** one email for each claimed row, each given 5 seconds.
4. **One transaction** records what each send came to.

The claim is made before anything is sent, and `raised_at` is never cleared. That is the
whole of "once":

| Case | What happens |
|---|---|
| Two runs at once | The second finds `raised_at` set and changes nothing. One email. |
| A run cut off between the claim and the send | The alert is raised and no email went out. `mail` stays NULL. No later run sends it. The banner shows. |
| A run cut off after the send, before it is recorded | The same row, `mail` NULL. Not sent again. |
| A send that Cloudflare refuses, or that does not answer in 5 seconds | Recorded as `failed` with the exact text. Not tried again. The banner shows. |
| Answers failing one after another | One email, counting all of them (see "When"). |
| The problem ends and the same kind comes again in the same quiz | No second email. The banner comes back, unless it was dismissed. |
| Both kinds in one quiz | One email of each, never a third. |

A failed send is not repeated because a cut-off or a timeout leaves it unknown whether the
message left, and sending again could deliver it twice.

At most two alerts are raised in one run. More wait for the next minute.

### When

**Paused: after 15 minutes.** A failing endpoint is paused for 1, 2, 4, 8, 16, 32 and then
60 minutes (ADR 0030), so after a first failure at minute 0 the tries come at minutes 1,
3, 7 and 15. A quiz that has been seen stopped for 15 minutes has outlived five failures
in a row. A failure that clears before that (three failed tries and a fourth that works; a
provider's "retry after 10 minutes"; an outage of 14 minutes) sends nothing and shows
nothing. A quiz first seen stopped by the run at minute 1 is told by the run at minute 16.

**Couldn't be marked: as soon as nothing else of the quiz is still to be marked**, and
after 15 minutes in any case. An answer that is given up on does not come back by itself,
so there is no hiccup to wait out. Waiting for the quiz's other answers is what makes
answers failing one after another one email that counts them all.

### Nothing from before this went live

`marking_alert_start.finished_after` is the finish time of the last quiz finished before
migration 0016 ran, read from the attempts themselves. Only a quiz finished after it can
raise an alert. So a problem that was over, and one that was still standing, when this
went live send nothing and show nothing. It also means a quiz from before never alerts,
even for a new problem in it later (a retry of an old answer that fails again).

### Who is told

The address is `attempts.user_email` of the quiz the alert is about: the address its
taker signed in with through Cloudflare Access. The alerts read no other address, not the
admin list and not the users table. An admin who took a quiz is told as its taker.

Logs carry the kind of alert and what the email came to. They carry no address and no
failure text, because Cloudflare's refusal text can name the recipient. The failure's
exact text is kept on the alert's row only.

### The emails

Both extend the shared layout (`templates/email/layout.html`) through one template,
`alert.html`, and have a plain-text alternative with the same words in the same order.
Sender: `"The Quiz Room" <quiz-alerts@akshayprabhakant.com>`.

| | Marking paused | Couldn't be marked |
|---|---|---|
| Subject | `Marking paused: {quiz}` | `2 answers couldn't be marked: {quiz}` / `1 answer couldn't be marked: {quiz}` |
| Eyebrow | Marking paused | Couldn't be marked |
| Heading | 3 of your answers aren't marked yet / 1 of your answers isn't marked yet | 2 of your answers couldn't be marked / 1 of your answers couldn't be marked |
| Body | AI marking stopped before it finished your quiz. Your answers are saved, and they'll be marked automatically when it resumes. | AI marking couldn't mark every answer in your quiz. Your answers are saved, and you can retry marking from your results where that's possible. |
| Card | Quiz · Score so far · Not marked | Quiz · Score so far · Couldn't be marked |
| Button | See your results | See your results |

`{quiz}` is the quiz's name as History shows it. The card's quiz row is the topic and
that name; the last row reads "3 written answers" or "1 written answer". The button opens
`https://akshayprabhakant.com/quiz/results?attempt=<id>`: the attempt's id is in that
address and nowhere else in the message.

An email says nothing about itself: no id, no test wording, no note, no reason, model,
provider or time, and no address, the reader's own included.

**There is no unsubscribe link.** These are alerts about the person's own quiz, at most
two per quiz. To be looked at again when the app opens to the public, together with who
is alerted at all.

### The banner

- `GET /quiz/api/alerts` gives the reader the alerts raised for their own quizzes whose
  problem still stands and that they have not dismissed: the newest first, three at most.
  **It writes nothing.** So a banner is gone by itself once marking resumes or the answers
  are marked.
- **A "paused" banner stays between the end of a wait and the next try.** A pause ends up
  to a minute before the scheduled run that tries again, and nothing is known to be better
  until then. So this read, and only this one, still counts an answer as stopped for up to
  5 minutes after its `next_try_at` or the endpoint's `paused_until` has passed: after a
  pause, until the endpoint answers (which clears `paused_until`); after any other wait,
  until a run takes the answer. An answer woken by an admin or a working key
  (`next_try_at` empty or 0) does not count.
- `POST /quiz/api/attempts/{id}/alerts/{kind}/dismiss` stores `dismissed_at` on the
  alert's row, so the banner stays away on every device. 404 for a quiz that is not the
  reader's, 422 for an unknown kind.
- The banner shows under the masthead on the quiz home, History and a results page. It
  appears when the alert is raised, with the email, and needs no email: it shows when the
  send failed or the deployment has no binding.
- It says the same as the email in two sentences and names the quiz: "3 of your answers
  in **{quiz}** aren't marked yet. Your answers are saved, and they'll be marked
  automatically when marking resumes." / "2 of your answers in **{quiz}** couldn't be
  marked. Your answers are saved, and you can retry marking from your results where that's
  possible." With "See your results" and "Dismiss".
- **A quiz's own results page does not show the banners about that quiz.** The note under
  its title already says it. Banners about the reader's other quizzes show there.
- A page asks once when it opens and when its tab is looked at again, and every minute
  only while it shows a banner and for five more reads after its last one has gone, so a
  banner that belongs back comes back without a reload.
- "See your results" is a link and "Dismiss" a button. A button keeps the browser's own
  line height where a link styled as a button has 1.1, which set "Dismiss" two thirds of
  a pixel lower in a box of the same height. In the banner both are laid out the same
  way.

### Marking is untouched

The alert service is given the database, the clock and the mail sender. It is not given
the evaluator, the keys or the marking store, so it cannot make a model call. It runs
after the scheduled run's marking has ended, and everything it raises is caught and
logged as `alert_error`. A send is given 5 seconds; two sends run at once.

### The Worker

`entry.py` loads `mail_templates` at start again, as ADR 0027 had it, and passes the
binding's sender (`worker_mail`) to the alerts. `wrangler.jsonc` configures
nothing new: the same `send_email` binding, which limits the sender and not the recipients.

### Also in this change

- **The admin's list of answers that couldn't be marked hides "Retry marking" for an
  answer too long to send.** Its reason stays. A retry of it could only fail again (ADR
  0032 did the same on the taker's side). The list's items carry `too_long`.
- **A model answer that is one long unbroken string wraps inside its card** on the
  results page, at desktop and phone widths. ADR 0032 named this as seen and not fixed.

## Consequences

- A taker learns that marking has stopped, or that an answer couldn't be marked, without
  opening the app.
- **An idle scheduled run is two database reads a minute, where ADR 0030 had one.** A run
  that raises alerts adds 5 subrequests at most: the read, the transaction, two sends and
  the transaction that records them. The worst-case run is 39 + 4 + 5 = 48 of the
  Workers Free plan's 50, where it was 43. Whether a send counts as a subrequest is not
  stated in Cloudflare's pages; it is counted as one. The account is on Workers Paid,
  whose limit is far higher; 50 is this design's own ceiling.
- **While a limit is reached or no evaluator is set up, every quiz submitted sends its
  own "Marking paused" email** after 15 minutes. One per quiz is the owner's rule;
  combining is issue 41.
- "They'll be marked automatically when it resumes" is true for "not set up" only once
  the owner adds an evaluator.
- A send that fails for a passing reason loses that one email. The banner still tells the
  taker.
- Cost: Workers Paid includes 3,000 emails a month, then $0.35 per 1,000 (Cloudflare's
  pricing page, read 2026-12-24). A quiz sends two at most.
- The Worker loads Jinja at start again.

## Alternatives rejected

- **Sending first and recording after.** Two runs at once, or a run cut off after the
  send, would send twice.
- **Trying a failed send again.** After a timeout or a cut-off nobody knows whether the
  message left. Proposed as an option (twice more, on a definite refusal only) and not
  chosen.
- **A shorter or longer wait.** 7 minutes tells the taker after four failures, 31 after
  six, 60 once the pauses have reached their longest. Proposed and not chosen.
- **A banner only, or no alert, for "limit reached" and "not set up".** Proposed and not
  chosen.
- **Drawing the go-live line at the problem's start, not the quiz's finish.** Exact for
  "couldn't be marked" (`failed_at`), but a pause has no stored start, so an old quiz
  still paused at go-live would send.
- **A table of sent emails beside the alerts.** One row per quiz and kind already says
  everything that is read.
- **Showing the quiz's own banner on its results page without the link.** Built first;
  the owner asked for it not to show there.
- **An admin "send me a preview" button to prove sending.** It would put back what ADR
  0028 removed and prove only the binding and the templates.

## Evidence

No email was sent to anyone by any test or check, no provider was called, nothing was
deployed, and nothing was changed at Cloudflare. The evaluator and the mail binding in
the tests are stand-ins, named as such where they are defined; every address is an
`example.com` one.

- `backend/test/test_alerts.py`: the real `Api` in-process over a real SQLite database
  with every migration, a stand-in evaluator and a stand-in mail binding that only
  records what it is handed.
  - One email per quiz and kind under two scheduled runs at once, and under eight claims
    sent at the same moment from separate connections; none later after a run cut off
    after the claim or after the send; one for answers failing one after another; none
    for a second pause, or a retry that fails again, in the same quiz; one of each kind
    for a quiz with both.
  - Nothing for three failures that clear by minute 7, a "retry after" of 10 minutes or
    an outage of 14; one email at minute 16 for a pause that lasts.
  - "Not set up" and a reached limit send the "Marking paused" words. A monthly cap of 0
    stops marking with no call, tells the taker at minute 16, and marking resumes within
    a minute of the cap being lifted, with one call per answer and no second email.
  - Each email goes to the taker of its own quiz and to nobody else, with the admin and
    takers of quizzes without a problem present.
  - The same course of events with a working send, a refused one, one that never answers,
    one that raises and no binding leaves the marks, the scores, the ledger of calls, the
    stand-in's call count and the endpoint's state identical. The alerts write to
    `marking_alerts` only.
  - Every word of both emails, in HTML and plain text, singular and plural. No id but the
    one in the results link, no address, no test wording.
  - The banner appears with the alert, is the reader's own only, is dismissed for good,
    goes when the problem ends, and its read writes nothing. It stays between the end of a
    pause, or of an hourly wait, and the next run, and while that run is trying; it goes
    when the endpoint answers or an admin wakes the answers.
  - A database with problems from before migration 0016 sends nothing and shows nothing
    over six hours; a quiz finished afterwards does alert.
- `backend/test/test_migration.py`, `MarkingAlertsMigrationTest`: 0016 adds two tables
  and one index and changes no existing table or row; the line is the last finish time,
  or 0 with no finished quiz; the Worker from before it still marks.
- `backend/test/test_entry.py`: the scheduled handler sends an alert through the binding
  it is given; an idle scheduled run is two reads and no write.
- `backend/test/test_marking_parallel.py`, `test_marking_recovery.py`: the subrequest
  counts with the alerts' read, and the 50 ceiling.
- `backend/test/test_marking_retry.py`: the admin's list marks an answer too long to send.
- `frontend/lib/alerts.test.ts`: the banner's words, its link, and which banners a
  results page leaves out.
- `frontend/shell-contract/overflow.test.mjs`, in Chrome at 1280 and 390 px: the banner's
  words, link and Dismiss on the quiz home and History; "Dismiss" on the same line as
  "See your results"; a results page without its own quiz's banner and with the other's;
  a dismissal sent once and kept; a banner gone without a reload when the server no
  longer lists it, and back without one when it is listed again, with five more reads
  after the last banner and no repeated read on a page that showed none; a
  3,600-character unbroken model answer inside its card; the admin's list without
  a retry for the answer too long to send; and the admin page saving a monthly
  cap of 0 as 0, showing it, and saving an emptied field as no cap.
- Measured under Pyodide 3.14 in Node on a development machine, with the app's own code:
  the first render of an alert takes 12 ms and later ones 0.14 ms; loading Jinja and
  compiling the templates takes 161 ms; a send whose promise never resolves is given up
  on time and recorded as failed. ADR 0027 measured about 25 ms of CPU for one render in
  the live Worker.
- Cloudflare's documentation, read 2026-12-24: on Workers Paid with an onboarded sending
  domain, Email Sending delivers to any recipient; the `send_email` binding "adds no
  recipient restriction of its own"; 3,000 emails a month are included, then $0.35 per
  1,000. Email Sending is in beta.

## What is not covered

- **No real email has been sent by this code.** That Cloudflare accepts an alert from the
  live Worker, and that it arrives, is unproven until the first one. The owner chose to
  prove it by taking a quiz with the evaluator's monthly cap at 0. That works only while
  the entry has a price above 0: with both prices at 0 a call is estimated at nothing and
  is made in spite of the cap. That is how marking's cap check reads, and it is not
  changed here.
- **Delivery to an address that is not verified on the account** has never been tried.
  If Cloudflare refuses it, the send is recorded as failed and that taker gets the banner
  only. The account's daily sending quota is not stated in Cloudflare's pages.
- **The deployed runtime.** The tests run the Worker's code in CPython against SQLite.
  The CPU of the new scheduled run in the live Worker is not measured; the whole Worker
  was not run in the local Workers runtime.
- **How the emails look in a mail client.** They were looked at as Chrome draws them, at
  desktop and phone widths.
- **Live marking is still not proven** by items 1 to 4 or this one: no real submit has
  run yet.
- **An unsubscribe link, and who is alerted**, are to be looked at again when the app
  opens to the public.
- Combining several quizzes into one email is issue 41. Alerts to admins are not built.
