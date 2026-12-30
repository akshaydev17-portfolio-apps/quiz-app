# Architecture Decision Records

Numbered by adoption; 0019 is reserved for a decision of the quiz MCP server's later
steps. 0017 and 0020 were too, and are not used: 0025 records both decisions.
Each follows the traditional schema:
**Status · Context · Decision · Consequences** (some add *Alternatives rejected*
or *Open questions*).

| # | Title | Date | Status |
|---|---|---|---|
| 0001 | Topology — Worker + D1 + static-assets Worker under `/quiz` | 2026-10-24 | Accepted |
| 0002 | Identity resolves behind a port (`IdentityProvider`) | 2026-10-24 | Accepted |
| 0003 | Cloudflare Access email-OTP gate; `ADMIN_EMAILS` derives the admin role | 2026-10-24 | Accepted |
| 0004 | Time is server-authoritative | 2026-10-24 | Accepted |
| 0005 | An attempt owns an immutable paper | 2026-10-24 | Accepted |
| 0006 | Pause is atomic — optimistic continuous, confirmed at the boundary | 2026-10-24 | Accepted |
| 0007 | Delete unlinks and never closes an attempt | 2026-10-24 | Accepted |
| 0008 | The plugin ships a public Google OAuth client | 2026-10-25 | Superseded by 0014 |
| 0009 | The signed-out View is a fixed Access Bypass list; the Worker still owns refusal | 2026-11-12 | Accepted (amended 2026-12-30 by 0036: the Access check runs in a release, not on every push to `main`; and by 0038: the list gains `/quiz/release-notes`) |
| 0010 | Subjective answers are marked by an AI evaluator, out of 4 and never below 0 | 2026-11-13 | Accepted (amended 2026-12-23 by 0029: one call per answer replaces the one bundled call; and by 0030: marking runs in the background, and nothing is scored 0 for a reply that cannot be used; and 2026-12-25 by 0034: the whole feedback is stored and shown) |
| 0011 | Evaluator keys are entered on the admin page and sealed; money shown is real or the app's own tracking | 2026-11-14 | Accepted (amended 2026-12-23 by 0029: a call carries one answer and takes one of its endpoint's five slots; and by 0030: only a key that cannot be used or a reached cap sends an answer to the next entry, and waiting answers are retried by rule) |
| 0012 | Admin authoring moves from two skills to an MCP server in the plugin; both skills retire and the server serves the writing craft | 2026-12-22 | Accepted (amended 2026-12-22: the first writes, the guide gate and the write allowlist; the skills were removed at 0.7.0, by 0014) |
| 0013 | The MCP server signs in through `cloudflared`, with a person at the browser | 2026-12-22 | Accepted |
| 0014 | The two skills, the Gmail server and the shipped OAuth client are removed at 0.7.0 | 2026-12-22 | Accepted |
| 0015 | A set edit commits whole or not at all, and a write that read an older revision is refused | 2026-12-22 | Accepted (amended 2026-12-22: the revision guard) |
| 0016 | A set that changes group takes the next number there; the sets it leaves are not renumbered | 2026-12-22 | Accepted |
| 0018 | A move takes its topic and subtopic from the caller, creates what is missing, and renumbers only the set it moves | 2026-12-22 | Accepted |
| 0021 | A set is deleted only by its exact name and at the revision read, after its export is on disk | 2026-12-22 | Accepted |
| 0022 | The plugin stays in quiz-app's own marketplace and serves Claude Code first | 2026-12-22 | Accepted (amended 2026-12-22: DSH is served the same server) |
| 0023 | One validator: the backend's, with one copy in the plugin held to it by one test | 2026-12-22 | Accepted (amended 2026-12-22 by 0014: the skills' scripts are gone) |
| 0024 | A question has a version, and a save carries only what changed: two editors of different questions both save | 2026-12-22 | Accepted |
| 0025 | The edit tools send the one save route in four shapes; a question edit is checked by its version, and a new question waits for the guide | 2026-12-22 | Accepted |
| 0026 | The plugin is released with every batch of tools: its version rises in the change that adds them | 2026-12-22 | Accepted (amended 2026-12-22 by 0014: 0.7.0 removes the skills) |
| 0027 | The app sends its own email through the Worker's binding, and one test alert from its scheduled job proves it | 2026-12-23 | Accepted (amended 2026-12-23 by 0028: the test alert, its trigger and its admin card are removed) |
| 0028 | The test alert, its cron trigger and its admin card are removed once the test passed; the sending code and the email layout stay | 2026-12-23 | Accepted (amended 2026-12-23 by 0030: the Worker has a scheduled job again, for marking; and 2026-12-24 by 0033: the app sends email again) |
| 0029 | A written answer is marked by its own model call, at most five at a time per model endpoint; saving a mark re-totals the score from the stored rows | 2026-12-23 | Accepted (amended 2026-12-23 by 0030: marking runs after the response and retries by rule) |
| 0030 | Marking runs in the background and recovers by itself: a head start after submit, and a sweep every minute | 2026-12-23 | Accepted (amended 2026-12-23 by 0031: what the taker is told, and no reload; and by 0032: a taker or an admin can set one answer to be marked again; and 2026-12-24 by 0033: the scheduled run also tells a quiz's taker) |
| 0031 | A written answer without a mark says which of five statuses it is in, and the open results page asks for new marks with a read that never starts marking | 2026-12-23 | Accepted (amended 2026-12-23 by 0032: a retry on the results page and in History, and History's score in two lines) |
| 0032 | An answer that couldn't be marked can be set to be marked again: by its taker five times a day, by an admin without a limit, in one guarded write | 2026-12-23 | Accepted |
| 0033 | A quiz's taker is told once, by email and by a banner, when marking stops or an answer couldn't be marked | 2026-12-24 | Accepted (amended 2026-12-30 by 0036: the email is sent only where the Worker's `OUTBOUND_MAIL` var says `on`, which pre-prod's does not) |
| 0034 | The evaluator's whole feedback is stored, in a second column, and long feedback opens and closes on the results page | 2026-12-25 | Accepted |
| 0035 | The guide suggests a time limit from the finished set's written and choice questions: 3 minutes and 30 seconds each | 2026-12-25 | Accepted |
| 0036 | A merge deploys to pre-prod only; a release, started by hand, promotes the commit to the live site; pre-prod sends no email | 2026-12-30 | Accepted (amended 2026-12-30 by 0037: a model endpoint's label is declared as not an address, and the tool's actions are at `v7.1.0`; and by 0038: a release is started with a version, the gate asks pre-prod's release record about it, and a second job tags the commit) |
| 0037 | In the pre-prod copy a model endpoint's label is declared as not an address; the tool's actions move to v7.1.0 | 2026-12-30 | Accepted (amended 2026-12-30 by 0038: the tool's actions are at `v9.0.0`, and release notes by version are taken up) |
| 0038 | A release has a version, a public release-notes page and a tag; the tool's actions move to v9.0.0 | 2026-12-30 | Accepted (amended 2026-12-30 by 0039: site-shell draws the page) |
| 0039 | site-shell draws the release-notes page | 2026-12-30 | Accepted |
