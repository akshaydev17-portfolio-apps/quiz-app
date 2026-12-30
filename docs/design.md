# quiz-app — design

Invite-only, timed, multiple-choice quizzes at `akshayprabhakant.com/quiz`.
Built on the same stack and conventions as `ai-chat-archive`, so the two
projects share their deploy approach, their auth model and the habits they're
built with.

Calls marked **(my call)** were not specified and are open to change.

---

## 1. What it must do

- Questions belong to a **set**. A set belongs to a **topic** (a course, such as
  RAG or Harness Engineering), and optionally to a **subtopic** inside it (a
  module or a concept). A set may also carry a difficulty and/or be
  scenario-based. "Set N" is a number within that group, not typed by hand:
  `RAG › Embeddings and vector space · Set 1`,
  `Harness Engineering › Prefix caching · Scenario · Set 1`,
  `RAG › Easy · Set 2` (whole-course).
- Each question has **N options** (any N ≥ 2). The frontend renders them
  dynamically, with no fixed A–D layout.
- **Any number of options may be correct**, for example A, B and D out of A–E.
- A set has an optional **time limit in whole minutes**. `NULL` means untimed.
- When time runs out the quiz **halts and redirects to the scores page**.
- **No feedback during the quiz.** Grading happens only on (a) the deadline
  passing, or (b) Submit followed by confirming the dialog.
- **Invite-only.** Cloudflare Access with email OTP, exactly as in the
  archive: email → OTP from Cloudflare → in.

**Non-goals for v1:** other question types (free text, ordering), leaderboards,
anti-cheat (tab-switch detection, proctoring), public sharing of results.

---

## 2. Topology

```
akshayprabhakant.com/quiz/api/*   → quiz-app-backend   (Python Worker, D1; a send_email
                                    binding for the alerts to a quiz's taker, ADR 0033)
akshayprabhakant.com/quiz*        → quiz-app-frontend  (static-assets Worker)
akshayprabhakant.com/api/*        → ai-chat-archive backend   (untouched)
akshayprabhakant.com/chat-archives/*, /_next/* → archive frontend (untouched)
everything else                   → GitHub Pages portfolio     (untouched)
```

- The frontend route is `quiz*`, not `quiz` + `quiz/*`: a route matches the
  whole URL including the query string, so only a trailing `*` catches
  `/quiz?x=1`. The Worker hands every other path the route catches
  (`/quizzes`, `/quiz.html`) back to GitHub Pages unchanged with `fetch(req)`.
- **Most-specific route wins**, so `/quiz/api/*` beats `/quiz*`. This is the
  same mechanism the archive relies on for `/api/*` vs GitHub Pages.
- **The API lives under `/quiz/api/*`, not `/api/quiz/*`**, so the archive's
  Worker route stays exactly as it is, and one Access application covers the
  whole quiz app.
- **The Next.js `basePath` must be `/quiz`.** The archive frontend already
  claims `akshayprabhakant.com/_next/*`. Without a basePath the quiz's chunks
  would be served by the archive's Worker and 404.
- Same hostname, so the `CF_Authorization` cookie covers both the pages and
  the API: one sign-in.
- New D1 database `quiz-app`, created with `--location apac` like the archive.
- `workers_dev: false` on both Workers, reached via Routes and never a Custom
  Domain (a Custom Domain would swallow every path).

### Auth

Simpler than the archive. Nothing in the quiz app is public, so **one Access
application on `akshayprabhakant.com/quiz` and `/quiz/*`** with an email OTP
policy listing invited addresses.

- **The invite list is the Access policy.** Adding a friend means adding their
  email in Zero Trust → Access → the app's policy. No app code is involved.
- Since Access sits in front of every quiz path, `ctx.access` is present on
  every API request. The backend reuses the archive's `IdentityProvider` port
  as is (`CloudflareAccessIdentity` in prod, `DevIdentity` locally) and still
  **fails closed**: no identity means 401.
- On first authenticated request, upsert a `users` row with role `solver`.
  Access gives only an email, so `display_name` starts empty, and the first
  visit shows a one-time **"What should we call you?"** prompt
  (`PATCH /me {display_name}`). The masthead shows the name, falling back to
  the email until it is set.
  Admins are bootstrapped from a Worker secret `ADMIN_EMAILS`, which keeps your email out of the repo. **(my call)**
- Query strings are fine here (e.g. `/quiz/play?attempt=…`). The archive
  avoided them only because Access can't scope a policy by query string. With
  one policy covering everything, that doesn't matter, and it lets a static
  export serve dynamic pages without a path-rewriting Worker.

---

## 3. DB schema (D1)

Source of truth: [`backend/migrations/0001_init.sql`](../backend/migrations/0001_init.sql).
It has been checked against SQLite: these all reject bad rows — the
one-open-attempt index; the no-duplicate-"Set N" index; the rule that a
subtopic must belong to its set's own topic; the difficulty, display-name and
`time_limit_minutes > 0` checks; and the rule that an expired attempt must
have been timed.

```
users(email PK, display_name, role[solver|admin], created_at)

topics(id, slug UNIQUE, name, description, position, created_at)       RAG, Harness Engineering
  ├─< subtopics(id, topic_id, slug, name, position)                      Embeddings…, Prefix caching
  │     └─< quiz_sets.subtopic_id  (NULL = whole-topic set)
  └─< quiz_sets(id, topic_id, subtopic_id NULL,
  │             difficulty NULL[easy|medium|hard], style[standard|scenario],
  │             seq ("Set N"), title NULL (override), description,
  │             time_limit_minutes NULL=untimed,
  │             scoring_policy[all_or_nothing|partial] (stored; no longer decides marking),
  │             shuffle_questions, shuffle_options (on unless the author turns one off),
  │             reveal_answers,
  │             max_attempts NULL=unlimited,
  │             status[draft|published|archived], visibility[public|private],
  │             revision (starts at 1, +1 on every admin write to the set),
  │             created_by, …)
  │     └─< questions(id, set_id, position, prompt(md), explanation(md), points,
  │                       kind[choice|subjective], model_answer(md) NULL,
  │                       version (the set's revision when last written or moved))
  │           └─< options(id, question_id, position, body(md), is_correct)   -- none for subjective
  │
  └─ quiz_sets ─< attempts(id uuid, set_id NULL=set deleted, user_email,
                           topic_name, subtopic_name, difficulty, style, seq, title,
                           scoring_policy, reveal_answers,
                           started_at, deadline_at NULL=untimed, finished_at,
                           status[in_progress|submitted|expired],
                           score, max_score, paused_at)
                    ├─< attempt_questions(attempt_id, source_question_id, position,
                                          prompt, explanation, points,
                                          kind, model_answer)                -- the paper
                    │        └─< attempt_options(attempt_question_id, source_option_id,
                    │                            position, body, is_correct)
                    ├─< attempt_selections(attempt_id, attempt_question_id, attempt_option_id)
                    ├─< attempt_text_answers(attempt_id, attempt_question_id, body ≤ 10,000 chars, saved_at)
                    └─< attempt_results(attempt_id, attempt_question_id, awarded_points, is_correct)
```

Design notes:

| Decision | Why |
|---|---|
| `is_correct` lives on each **option row** | This is what allows "A, B, D are correct". A question's answer key is `{option ids where is_correct = 1}`. |
| ≥ 1 correct option per question is checked in **code** (`QuizValidator`, on publish) | A SQLite CHECK can't look at sibling rows. A trigger could, but it would also fire mid-edit while an author is adding options. |
| Letters A/B/C are **not stored** | They come from display order, which can be shuffled per attempt. Storing them would make the shuffle contradict them. |
| `deadline_at` is **computed once at start** and stored | The server's clock decides. Refreshing, closing or reopening the tab can't reset the timer. Time left is *derived* (`Attempt.remaining_ms`), never stored as a countdown: a stored remainder would freeze the moment the tab closes. |
| Time left is **computed by the server** wherever it is displayed | A paused attempt's `deadline_at` may already be in the past (the clock only extends on resume), so anything deriving a remainder from the deadline alone reads zero. The topics card carries `remaining_ms`, not `deadline_at`, for exactly this reason. |
| Partial unique index: one `in_progress` attempt per (set, user) | Pressing "Start" twice, or in two tabs, resumes the same attempt instead of creating a second one. |
| `attempt_selections` is one row per ticked option | Multi-select needs no JSON column. Saving an answer is a delete-then-insert of that question's rows in one D1 `batch()`. |
| A **subjective** question (`kind = 'subjective'`) has no options and an authored `model_answer`; the solver's typed answer is one `attempt_text_answers` row | Typed answers get their own table because `attempt_selections` is keyed and foreign-keyed by option. Saving replaces the row; blank text deletes it. The importer accepts `"type": "subjective"` with a required `model_answer`, optional `key_points` and no `options` or `points`; the take page answers it in a text box, and the admin editor switches a question between choice and subjective. How it is marked, and the `attempt_text_marks` and `evaluation_calls` tables, are ADR 0010; the `evaluator_keys` and `evaluator_entries` tables are ADR 0011; when a waiting answer is tried again (`next_try_at`, `bad_replies`, `lost_calls`, `cut_offs`, `failed_at`) and the `evaluation_endpoints` table of paused model endpoints are ADR 0030; its taker's retries of the day (`retry_day`, `retry_count`) are ADR 0032; the evaluator's whole feedback when it is longer than the 400 characters `feedback` holds (`feedback_full`, which readers prefer) is ADR 0034. |
| `scheduled_test_alert` holds at most one row (`CHECK (id = 1)`): `send_id`, `started_at`, `outcome` (`accepted`, `failed` or NULL), `finished_at`, `message_id`, `error` | No code reads or writes it. It is the record of the one test email the live Worker's scheduled job sent on 2026-12-23 (ADR 0027); the code that used it is removed and the table and its row are left in place (ADR 0028). |
| `marking_alerts` holds one row for a quiz and a kind of problem (`PRIMARY KEY (attempt_id, kind)`, kind `paused` or `could_not_be_marked`): `noticed_at`, `seen_at`, `raised_at`, `claim`, `mail` (`accepted`, `failed`, `none` or NULL), `mail_at`, `message_id`, `failure`, `dismissed_at`. `marking_alert_start` holds one row (`CHECK (id = 1)`): `finished_after` | The once-only record of the alerts to a quiz's taker (ADR 0033). The scheduled run notes a problem (`noticed_at`), keeps seeing it (`seen_at`) and raises it in one guarded write (`raised_at`, with the run's own `claim`) before it sends; what the send came to is written after. `raised_at` is never cleared, so a quiz gets one email of each kind at most. `dismissed_at` is the taker's dismissal of the banner. `finished_after` is the finish of the last quiz finished before the migration ran: only a quiz finished after it can raise an alert. |
| `attempt_results` is written **once**, at grading | Scores never move afterwards, even if an author later edits the question. |
| An attempt **owns its paper**: `attempt_questions`/`attempt_options` are copied at start | Editing or deleting a set must never rewrite a solver's record. Everything after "start" reads the paper, never `questions`/`options`, so the live set can change freely. `source_*_id` is provenance only, deliberately without a foreign key. |
| The paper is written in **served order**; shuffle happens once, at start | Resuming, re-reading and reviewing all get the same order without re-deriving it, so a later edit to `shuffle_*` cannot reorder a running attempt. |
| `shuffle_questions` and `shuffle_options` are **on by default** | Each new attempt gets a fresh question and option order. Imports default both to true and migration 0006 turned both on for existing sets. An author turns `shuffle_options` off for a set whose options or explanations depend on position ("All of the above", "the first option is right"), and `shuffle_questions` off for one whose questions refer to each other ("the previous question"). The D1 column DEFAULTs are still 0 (changing them needs a `quiz_sets` rebuild that would cascade through questions and attempts), so nothing may rely on them: every write path sets both columns explicitly. |
| Name ingredients and `scoring_policy`/`reveal_answers` are **copied onto the attempt** | Grading and display use the rules in force when the attempt started. Renaming or re-policying a set cannot rewrite history or change a score mid-attempt. |
| `attempts.set_id` is **nullable**, `ON DELETE SET NULL` | A set can be hard-deleted while attempts on it survive, unlinked, still showing their score, name and breakdown. |
| Pause **carries the pending answers** and commits them with `paused_at` in one batch | Once paused, an attempt accepts no writes. Saving first and pausing after left a window where an answer could be lost behind the frozen state. |
| Topic → optional **subtopic** → set (not a strict 3 levels) | Some quizzes cover a whole course ("RAG, Easy, Set 1"), others one module or concept ("Prefix caching, Set 1"). A nullable `subtopic_id` covers both without inventing a "General" subtopic. |
| Subtopics are **authored freely**, not seeded from the coursework folders | "Prefix caching" is a concept inside a module, not a module itself. Coursework modules are a good starting list, not a constraint. |
| **Difficulty and style are separate columns**, both optional | "Easy" and "scenario-based" are independent: a set can be both. As columns rather than free-text tags they can be filtered and grouped. |
| **Set names are derived**, not stored: `[subtopic] · [difficulty] · [Scenario] · Set {seq}` | `seq` is assigned as max+1 within its (topic, subtopic, difficulty, style) group, so "Set 2" can't be mistyped. An optional `title` overrides the name for one-offs. An edit that changes difficulty or style moves the set to another group: it takes max+1 there, and the sets it leaves keep their numbers (ADR 0016). A move to another topic or subtopic does the same (ADR 0018). |
| Composite FK `(subtopic_id, topic_id) → subtopics(id, topic_id)` | A set can't point at another course's subtopic. D1 enforces foreign keys by default. |
| Epoch-ms integers for all times | Deadline checks become integer comparisons, with no ISO parsing in Python or JS. |

**Editing, deleting and playing at the same time.** Because each attempt froze
its own paper at start, the three actions no longer conflict:

- **Editing** a set that has been played is allowed and takes effect for the
  next attempt only. Nothing an existing attempt reads is touched, so a paused
  solver resumes into the quiz they started. An edit replaces the set's settings
  and all its questions in one D1 batch, so it is stored whole or not at all: a
  failure part-way leaves the set, published or not, exactly as it was (ADR 0015).
- **Two editors of one set** do not overwrite each other. Every set has a
  `revision` that each admin write raises by one. The admin reads return it, and
  a write that sends back the revision it read is refused with `409`, having
  stored nothing, when the set has been written since. The check is made by the
  write itself, so of two writes that read the same revision only one can land.
  A write that sends no revision is not checked (ADR 0015, the revision guard).
- **Two editors of different questions** both save. Every question has a
  `version`: the revision of its set at the write that last wrote or moved it.
  A save sends only what changed (`PATCH /admin/sets/{id}`), each changed
  question with the version read for it, and is refused with `409`, naming the
  questions and having stored nothing, only when one of those was written or
  moved since. It raises the set's revision and stamps it on the questions it
  wrote, so a whole-set edit from an older read is still refused. A change to the
  whole quiz (its settings, adding or deleting a question) sends the set's
  revision and is checked against it as before. A question is added at
  the end and moves nothing. Deleting one moves the questions after it and
  restamps them, so a save to one of those from an older read is refused rather
  than landing on the wrong question (ADR 0024).
- **Moving** a set to another topic and subtopic changes where it is and nothing
  else of it. The caller names both, each an existing one or a new one, and the
  subtopic may be none. The set takes the next number where it lands; the sets it
  leaves are not renumbered, and a topic left empty stays. Attempts already
  started keep the topic, subtopic and name they were started under, because each
  copied them at its start. A move has to name the revision it read (ADR 0018).
- **Archiving** hides a set from solvers and changes nothing for attempts
  already on it; unarchiving is the same one-click status flip back.
- **Deleting** removes the catalogue — the set, its questions and options —
  and nothing else. Attempts keep their own copy, so history keeps the full
  per-question breakdown forever; only the catalogue entry is gone
  (`set_id` becomes NULL, the copied name stays).

This replaced an earlier design that **locked** any set with attempts and
demanded *Clone as new draft* to change it. That made every played set
permanently read-only, which is exactly the wrong trade: deleting a quiz is an
authoring act and must not rewrite a solver's record.

The cost is duplication: one copy of the questions per attempt (a 10-question
set is ~8 KB of text per attempt; media is copied as URLs, never bytes). If that
ever becomes expensive, the fix is content-addressed versions — hash the paper
and share one row-set between attempts that were served identical content.

---

## 4. Backend

Python Worker, same layout and conventions as `ai-chat-archive/backend`:
ports as ABCs, frozen dataclasses for the domain, a composition root in
`entry.py`, three repository implementations (D1, SQLite, in-memory) checked by
one contract test, and a stdlib `local_server.py`.

```
backend/
├── quiz_app/
│   ├── entry.py              # WorkerEntrypoint: composition root + routing
│   ├── auth.py               # IdentityProvider port (copied from the archive)
│   ├── models.py             # Topic, QuizSet, Question, Option, Attempt, …
│   ├── ports.py              # QuizCatalog, QuizAuthoring, AttemptRepository, Clock
│   ├── timing.py             # TimeLimit: NoTimeLimit | FixedTimeLimit
│   ├── scoring.py            # ScoringPolicy + ScoringPolicyFactory
│   ├── shuffle.py            # deterministic, attempt-seeded ordering
│   ├── services/
│   │   ├── attempts.py       # AttemptService: start/resume, save, submit, expire
│   │   ├── grading.py        # Grader: answers × answer key × policy → results
│   │   └── authoring.py      # AuthoringService + QuizValidator + JSON import
│   ├── serializers.py        # SolverView vs ReviewView (see "leak-proofing")
│   ├── repository_d1.py
│   ├── repository_sqlite.py  # local dev
│   └── repository_memory.py  # tests
├── local_server.py
├── test/
│   ├── test_repository_contract.py   # same assertions × 3 repositories
│   ├── test_scoring.py
│   ├── test_attempt_lifecycle.py     # uses FakeClock: expiry without sleeping
│   └── test_no_answer_leak.py        # no solver payload ever contains is_correct
├── migrations/0001_init.sql
└── wrangler.jsonc
```

### API

All paths are under `/quiz/api`. All require an identity except `/public/*`
(below), and answer `401` without one. `attempt` endpoints also require
`attempt.user_email == caller` and return **404, not 403**, otherwise, so an
attempt's existence isn't revealed.

| Method & path | Does |
|---|---|
| `GET  /me` · `PATCH /me` | email, display name, role · set your display name (the first-visit prompt) |
| `GET  /topics` | topics → subtopic groups → published sets you may take (private ones for admins, or for a solver with an attempt open on it): derived name, chips (difficulty, scenario, time limit, question count), your last score, with `provisional` while a written answer of that attempt has no mark |
| `GET  /sets/{id}` | set intro: rules, time limit, `question_count` and how many of them are subjective (`subjective_count`), attempts used / allowed, and `marking_unavailable` (`not_set_up`, `paused` or `limit_reached` when the set, or on Resume the paper already started, has written questions and no marking call could be made right now, else `null`; ADR 0031). No questions. A private set is 404 unless you are an admin or have an attempt open on it. |
| `POST /sets/{id}/attempts` | **start or resume**: returns attempt, `deadline_at`, `server_now`, questions in solver view (each with its `kind`; a subjective one has no options and carries its `max_text_length`), saved `selections` and typed `texts`. A new attempt on a private set is 404 unless you are an admin; an open one always resumes. |
| `GET  /attempts/{id}` | resume (same payload). **Lazily expires** if past deadline (see below). |
| `PUT  /attempts/{id}/answers/{questionId}` | body `{"option_ids":[…]}` for a choice question or `{"text":"…"}` for a subjective one, autosave. Blank text clears the answer. 409 if finished, 422 if an option isn't in that question, the answer doesn't suit the question's kind, or the text is over its question's `max_text_length` (ADR 0010). `POST /attempts/{id}/pause` takes the same answers, each with its `question_id`. |
| `POST /attempts/{id}/submit` | grade now (idempotent: a second call returns the same result). Responds once the answers are saved; written answers are marked afterwards (ADR 0030). |
| `GET  /attempts/{id}/results` | 409 while in progress. Review view after. A written answer without a mark carries its `marking_status` (ADR 0031). |
| `GET  /attempts/{id}/marking` | 409 while in progress. The score and each written answer's mark or `marking_status`, by question id: what the open results page asks again while marks are to come. A read only: it never starts marking and never closes an attempt (ADR 0031). |
| `POST /attempts/{id}/answers/{questionId}/retry-marking` | set one answer of yours that "couldn't be marked" to be marked again (ADR 0032). One guarded write; marking runs after the response. Always `200` for your own finished attempt: `waiting_again` lists the answers now waiting, `refused` gives a word for each that is not (`not_set_up`, `paused`, `limit_reached`, `none_left`, `too_long`, `not_needed`), and `marking` is what `GET …/marking` returns. Five accepted retries per answer per UTC day; a refusal uses none. 409 while in progress; 404 for a question that is not a written answer of it. |
| `POST /attempts/{id}/retry-marking` | the same for every answer of the attempt that can be retried now, one try each: what History's button sends. |
| `GET  /attempts` | your history. A row carries `ask_again_count`: how many of its answers a retry can be asked for now. |
| `GET  /alerts` | the banners to show you (ADR 0033): the alerts raised for your own quizzes whose problem still stands and that you have not dismissed, newest first, three at most. Each has `attempt_id`, `kind` (`paused` or `could_not_be_marked`), `quiz` and `answers`. A read: it writes nothing, so a banner is gone once its problem is over. A paused quiz still counts for up to 5 minutes after its wait has ended, until marking has been tried again. |
| `POST /attempts/{id}/alerts/{kind}/dismiss` | dismiss that banner for good, on every device. Answers what `GET /alerts` would now. 404 for a quiz that is not yours, 422 for an unknown kind. |
| `GET  /admin/sets` | every set in any status (admin): id, topic and subtopic names, derived name, status, visibility, question and attempt counts, `revision` |
| `POST /admin/sets` | import a set from JSON (admin); answers `{id, name, revision}`, and a new set is at revision 1 |
| `POST /admin/sets/{id}/publish` · `/archive` · `/clone` | lifecycle (admin). Publish and archive raise the set's revision; a clone is a new set at revision 1 and leaves its source unwritten. |
| `GET  /admin/sets/{id}` · `PUT /admin/sets/{id}` | the editor (admin): read a set with its answer key, its `revision`, each question's version (`question_versions`, a list beside `questions` in their order), its `attempt_count`, its `open_attempt_count` (the attempts in progress and not past their deadline: an untimed one in progress counts, a paused one counts whatever its deadline, one past its deadline does not even before it is closed) and its topic and subtopic by name and by slug (`topic_slug`, `subtopic_slug`) · replace its settings and all its questions, whole or not at all (ADR 0015); every question then takes the new revision as its version. The topic and subtopic are not editable here: `/topic` below moves a set. A change of difficulty or style renumbers the set in its new group (ADR 0016); `409` if that number is taken all the same, with nothing saved. |
| `PATCH /admin/sets/{id}` | save only what changed (admin, ADR 0024), whole or not at all. Body, every part optional and at least one of the last four present: `revision`; `settings` (only the fields named change); `questions: [{position, version, question}]` (replace in place; `position` from 1 as read, `version` as read); `delete: [positions as read]`; `add: [{question}]` (each at the end, in the order listed; a `position` here is refused). `revision` is required with `settings`, `delete` or `add`, and checked whenever sent. Answers `{id, name, revision, questions: [{position, version}]}`: the questions written or moved. `409` with `{"code": "stale_questions", "questions": [3, 8]}` when a question named is no longer at the version sent (written since, moved, or gone); `409` `stale_revision` when the revision sent is stale; `422` for a body an import would refuse; nothing is written in any of them. |
| `DELETE /admin/sets/{id}` | delete the set; its attempts stay, unlinked (admin, ADR 0007) |
| `POST /admin/sets/{id}/visibility` | body `{"visibility": "public" \| "private"}` (admin). Also settable on import, and by `PUT` or `PATCH /admin/sets/{id}` (the editor uses `PATCH`), where leaving it out keeps the current one. |
| `POST /admin/sets/{id}/topic` | move the set to another topic and subtopic (admin, ADR 0018). Body `{"topic": {"slug", "name"}, "subtopic": {"slug", "name"} \| null, "revision": n}`, all three required. Each of the two is found by its slug, keeping the name the app has, or created. The set takes the next number in the group it joins; nothing it leaves is renumbered or removed. One batch: `409` and nothing written, new topic included, when the revision is stale. A move to where the set already is keeps its number and raises its revision. Answers `{id, name, revision, topic, topic_slug, subtopic, subtopic_slug, seq, moved, topic_created, subtopic_created}`. |
| `GET  /admin/topics` | every topic with its slug, name and `set_count`, and its subtopics with slug, name and `set_count` (admin). Counts are of sets in any status; a topic or subtopic no set is under is listed with 0. |
| every write to an existing set that takes it as optional: `PUT`, `PATCH`, `/publish`, `/archive`, `/visibility`, `DELETE` | takes an optional `"revision"` in its JSON body: the one the caller read. If the set is no longer at it the answer is `409` with `{"error": …, "code": "stale_revision"}` and nothing is written. Left out, the write is not checked (`PATCH` requires it for anything but a save of questions alone). Each of these except `DELETE` raises the revision by one and answers with the new one (ADR 0015). |
| `GET  /admin/sets/{id}/attempts` | who took it, scores (admin) |
| `POST /admin/attempts/{id}/answers/{questionId}/retry-marking` | set any answer that "couldn't be marked" to be marked again (admin, ADR 0032): no daily limit, the taker's count untouched, accepted while marking cannot run. Answers the evaluators page with `retry: {refused, waits_for}`. |

The `/public/*` routes are for the signed-out View. They are matched before the
identity check, never read or create a user, accept only `GET` (anything else is
`405`) and send `Cache-Control: public, max-age=60`. They serve published, public
sets only, and nothing of any person: no email, score, last attempt or open attempt.
They stay behind the quiz's Access app until a separate Access change makes them
public.

| Method & path | Does |
|---|---|
| `GET  /public/topics` | the `/topics` cards, without `last` and `open_attempt` |
| `GET  /public/sets/{id}` | a published, public set (drafts, archived and private sets are 404) with its questions in authored order, each with its `kind`, its options (none for a subjective question), their `correct` flags, the explanation and, for a subjective question, the `model_answer`. No points. When `reveal_answers` is false, `correct`, `explanation` and `model_answer` are `null`. |

### How time is enforced

The server's clock is the only one that counts. The browser just shows it.

1. **Start**: `deadline_at = now + minutes × 60 000`, or `NULL` if untimed.
2. **Display**: the response carries `server_now`. The browser stores
   `offset = server_now − Date.now()` and counts down to `deadline_at` against
   its corrected clock, so a wrong laptop clock doesn't matter.
3. **At zero**: the browser flushes any unsaved answer, calls `submit`, and
   redirects to `/quiz/results?attempt=…`.
4. **If the tab was closed**, nobody calls `submit`. Any read of that attempt
   (resume, results, history, `/topics`) first runs
   `AttemptService.expire_if_due()`, which grades whatever was saved and sets
   `status = 'expired'`. No cron is needed; a Cron Trigger sweep can be added
   later if admin views need finished rows without anyone opening them.
   **(my call)**
5. **Writes after the deadline** are rejected beyond a **10 s grace**, which
   absorbs the in-flight autosave at the buzzer. **(my call)**

### No feedback during the quiz

This is enforced by types, not just by convention:

- `QuizCatalog` (the port solver code depends on) returns
  `QuestionForSolver` / `OptionForSolver`. **These dataclasses have no
  `is_correct` field**, so solver code can't leak it by accident.
- The answer key is reachable only through `AnswerKeyReader`, which only the
  `Grader` holds, and through the public View (`GET /public/sets/{id}`). By
  owner decision, View shows the key of every published, public set with
  `reveal_answers` true to anyone, so a solver can read it while their own
  attempt on that set is open. Sets with `reveal_answers` false keep the key
  hidden on View too.
- `test_no_answer_leak.py` walks every solver endpoint's JSON and fails if
  `is_correct`, `explanation` or `score` appears before the attempt is
  finished.
- Saving an answer returns `204` with no body, so nothing hints at
  correctness.

### Scoring

Per question, `C` = correct option set and `S` = selected set.

Every attempt started now is marked by **`negative_marking`**:

- `S` empty (not attempted): −2.
- Otherwise `2 × |S∩C| − |S∖C|`: +2 per correct option ticked, −1 per wrong
  one. A correct option left unticked costs nothing.
- A question's maximum is `2 × |C|`, and the attempt's `max_score` is the sum.
  Questions and totals may be negative. The question's `points` weight plays no part.

`negative_marking` is frozen onto the attempt at start (`scoring.MARKING`),
whatever the set's own `scoring_policy` column says; that column is still stored
and accepted on upload but no longer decides marking. The older policies stay
registered only for attempts that started under them, which are graded and shown
by their own rule:

- **`all_or_nothing`**: full points iff `S == C`, else 0.
- **`partial`**: `points × max(0, (|S∩C| − |S∖C|) / |C|)`.

Under those two a blank scores 0. `attempt_results.is_correct` always records
exact match, so the review page can mark ✓/✗ under any policy. Choice awards are
written once, at submit or expiry, and never move; after that only the marking of a
written answer (below) changes a finished attempt's score.

A **subjective** question is marked by the AI evaluator, out of 4 and never below 0
([ADR 0010](adr/0010-subjective-answers-are-marked-by-an-evaluator.md)): a rubric level
0–4 against its model answer (and key points, if authored) is its mark; a blank one
scores 0 with no model call. It has no answer key and no `attempt_results` row, so the
choice grade is untouched; instead an `attempt_text_marks` row records it as `blank`,
`awaiting` (counting nothing yet) or `marked` (with feedback). An awaiting answer the
evaluator has given up on (`failed_at` set) is shown as `unmarked`, "couldn't be marked":
it has no award, is never scored 0, and counts like one still awaiting. `flagged` (0, for
review) is written by nothing now; answers flagged by an earlier version keep it.
It adds 4 to `max_score` at close; `score` is the choice score plus the written awards,
provisional while any answer is awaiting or couldn't be marked (`awaiting_count`,
`unmarked_count`, `provisional`). Results show it with `points` (4),
`awarded_points` (`null` unless marked), `evaluation`, `marking_status` (for an answer
without a mark, which of five it is: `being_marked`, `not_set_up`, `paused`,
`limit_reached` or `could_not_be_marked`, read from the stored marking state when asked;
[ADR 0031](adr/0031-a-written-answer-without-a-mark-says-which-of-five-statuses-it-is-in.md)), `ask_again` (for an `unmarked` answer, the retries
its taker has left today and when they return, else `null`;
[ADR 0032](adr/0032-an-answer-that-couldnt-be-marked-can-be-set-to-be-marked-again.md)), `feedback` (the evaluator's whole
feedback, never cut; [ADR 0034](adr/0034-the-evaluators-whole-feedback-is-stored-and-long-feedback-opens-and-closes.md)), the solver's
`text_answer`, and the `model_answer` when `reveal_answers` is on; never which provider
or model marked it. One call per written answer, at most five at a time per model
endpoint, each mark saved on its own with `score` re-totalled from the stored rows
([ADR 0029](adr/0029-a-written-answer-is-marked-by-its-own-call-at-most-five-at-a-time-per-model-endpoint.md)).

No request waits for the model, and no read calls it
([ADR 0030](adr/0030-marking-runs-in-the-background-and-recovers-by-itself.md)). A submit
saves, closes and responds; the same invocation then marks up to 10 of the attempt's
answers after the response (`ctx.waitUntil`). The Worker's `scheduled` handler, on the
cron trigger `* * * * *`, marks whatever is due, 13 answers a run: the rest of a long
attempt, an attempt that a read closed as expired, a run that was cut off, and answers
whose wait is over. A 429, a 5xx, a failed connection or a refusal of the entry (a 404
for a wrong model) pauses the model endpoint for every run (the provider's `retry-after`,
else 1, 2, 4 … 60 minutes; 6 hours once it has been tried and failed for a day) and counts nothing on the
answer. A timeout, an unreadable response or a refusal of the request itself (400, 413,
422) pauses it too and counts on the answer; six of those, or three replies that cannot be
used, and it couldn't be marked. A run that is cut off never ends an answer: another takes
it over after 3 minutes, and after longer each time (`cut_offs`), up to an hour. A key refused or out of credit sends the call to the next entry and
is tried again once an hour while an answer waits for it. With no entry, a reached cap
or a daily limit, no call is made and the answer is looked at again within the hour, or
at once when the admin saves a key, an entry or a cap, which also revives an answer that
couldn't be marked because its calls were lost. The admin re-run does the same on
a click and also takes answers that couldn't be marked. A retry, by the answer's taker
or an admin, makes one such answer due again, and marking takes it like any other
([ADR 0032](adr/0032-an-answer-that-couldnt-be-marked-can-be-set-to-be-marked-again.md)).
After its marking, the scheduled run tells a quiz's taker, once, by email and a banner,
that marking has been stopped for the quiz for 15 minutes or that an answer of it
couldn't be marked. It makes no model call and touches no mark
([ADR 0033](adr/0033-a-quizs-taker-is-told-once-by-email-and-banner-when-marking-stops-or-an-answer-couldnt-be-marked.md)).
An attempt started before written answers were marked (`subjective_marks` `NULL`) keeps
them unmarked: they add nothing to its score or `max_score`, and results show `points`,
`awarded_points` and `evaluation` as `null`. Such an attempt on a set of only subjective
questions scores 0 out of 0, so the results page, the set card and history read it as
"Not marked" instead of a score or a percent.

### Applying SOLID, OOP and patterns, where they're worth it

| Principle / pattern | Where | What it buys |
|---|---|---|
| **Strategy + Factory** | `ScoringPolicy` → `NegativeMarking`, `AllOrNothing`, `PartialCredit`. `ScoringPolicyFactory.for_name(attempt.scoring_policy)` maps the policy frozen on the attempt → instance via a registry dict. | This is the factory that pulls its weight: the policy is data in a row, and code needs an object. Negative marking was one class plus one registry line, and attempts that started under an older policy keep it. The `Grader` never changes (Open/Closed). |
| **Null Object** | `TimeLimit` ABC → `FixedTimeLimit(minutes)`, `NoTimeLimit`. Methods: `deadline(started_at)`, `is_expired(attempt, now)`. Built by `TimeLimit.of(set)`. | Untimed quizzes stop being `if deadline is not None` scattered through services and serializers. `NoTimeLimit.is_expired` just returns `False`. Both can stand in for each other (Liskov). |
| **Interface Segregation** | `QuizCatalog` (solver reads, no answers) vs `AnswerKeyReader` (grader only) vs `QuizAuthoring` (admin writes). One D1 class may implement all three. | Each consumer sees only what it needs, and the leak-proofing above falls out of this. |
| **Dependency Inversion** | Services take ports and a `Clock` in their constructor. `entry.py` wires D1 + `SystemClock` + `CloudflareAccessIdentity`, tests wire memory + `FakeClock` + `DevIdentity`. | Timeout tests advance a fake clock instead of sleeping, and the same services run in the Worker, locally and in tests. |
| **Single Responsibility** | `AttemptService` (lifecycle), `Grader` (marking), `QuizValidator` (publish rules), serializers (wire shape) | Each one has one reason to change. |
| **Guarded state transitions** | `Attempt` has `record_selection`, `submit(now)` and `expire(now)`, which raise `AttemptClosed` from any non-open state. | A full State-pattern class hierarchy would be overkill for 3 states and 2 transitions. An enum plus guarded methods on one class is enough. |
| **Repository + contract test** | three implementations, one test suite | Same as the archive: an implementation that drifts fails on its own. |
| **Not used (on purpose)** | a `QuestionTypeFactory` | The two question kinds (`choice`, `subjective`) differ only in a handful of `kind` checks in the attempt service, its D1 store and the serializers. Add it the day a third kind, or kind-specific grading, makes those checks spread. |

### Authoring in v1 (my call)

Sets are written as JSON, posted to `POST /admin/sets` (or loaded with a
`scripts/import_set.py` that calls it), then published, and revised in the
admin editor. JSON shape:

```json
{
  "topic": {"slug": "rag", "name": "RAG"},
  "subtopic": {"slug": "embeddings", "name": "Embeddings and vector space"},
  "difficulty": "medium", "style": "standard",
  "time_limit_minutes": 15, "scoring_policy": "all_or_nothing",
  "questions": [
    {"prompt": "Which of these change when you swap the embedding model?",
     "explanation": "…",
     "options": [
       {"body": "Every stored vector must be re-embedded", "correct": true},
       {"body": "The vector dimension may change", "correct": true},
       {"body": "The chunking boundaries", "correct": false},
       {"body": "Similarity thresholds need re-tuning", "correct": true}]},
    {"type": "subjective",
     "prompt": "In two or three sentences: why does a new embedding model force a full re-index?",
     "model_answer": "Each model learns its own vector space, so …",
     "explanation": "…"}
  ]
}
```

`topic` and `subtopic` are found by slug or created, `subtopic` may be
omitted (a whole-topic set), and `seq` is assigned by the server.
`QuizValidator` rejects any empty prompt and any `type` other than `choice`
(the default) or `subjective`. A choice question needs at least 2 options and
at least 1 correct one, and takes no `model_answer` or `key_points`. A subjective
question needs a non-empty `model_answer`, may carry `key_points` (1–6 short texts,
each one essential point of a full answer, at most 300 characters), and takes no
`options` and no `points` (it is always out of 4).

---

## 5. Frontend

Next.js (static export, `basePath: '/quiz'`), TypeScript, served by a
static-assets Worker, the same pattern as the archive. Clickable sketch:
[`design/sparks.html`](../design/sparks.html) (open `#play` or `#results` to
jump straight to those screens).

### Theme

The quiz must look like part of the same site as `my-github-io/index.html` and
`ai-chat-archive`. It uses their shared palette and type, not its own:

- **Tokens**: colours, elevation, card radius and fonts come from the shared
  site theme, which site-shell (`akshaydev17-portfolio-apps/site-themes`, `shell/`) adds at
  the edge: the frontend Worker passes every page through it, and it inlines
  the boot script and tokens in `<head>` and adds its picker script
  (`/_site/<id>/site.js`). Nothing theme-related is bundled into the build; a
  `:where(:root)` Classic Light block in `globals.css` covers site-shell being
  down (docs/deploy.md §D). `app/globals.css` aliases the app's own names to its tokens
  (`--paper` → `--surface`, `--ink` → `--text`, `--rule` → `--line`, …) and
  uses the theme's names (`--accent`, `--card`, `--card-line`, `--danger`,
  `--warn`, `--ok`, …) directly. The `--s1…--s7` spacing and `--ease` stay
  app-owned. Classic Light is the archive's palette: `--surface #EEF1F8`,
  `--text #0F1220`, `--accent #3A4BD8`, danger `#B00020`, warn `#8A5A00`,
  ok `#1F6B45` (for "your pick ✓" on the results page).
- **Type**: Newsreader for body and headings, IBM Plex Mono for labels, both
  loaded via `next/font`, as in the archive's `layout.tsx`.
- **The site's recurring elements**: a masthead with a 3px double rule; mono
  uppercase micro-cap labels and blue kickers; numbered section heads
  (`01 RAG`); cards (white in Classic Light) with a 3:1 border, a neutral ink shadow and a
  hover lift; mono pill chips; ink `.btn` turning accent on hover, with a
  `.ghost` variant; and the portfolio's three-cell hairline `.stats` row for
  the score.
- **Themes.** The masthead carries the shared theme picker,
  `<site-theme-picker>` (System plus every site theme, light and dark), which
  site-shell's script defines. The choice lives in the `site-theme`
  localStorage key shared by every app on the origin, and site-shell's inline
  head script applies it before first paint. Fenced-code syntax colours follow the
  theme's colour scheme (GitHub Light or GitHub Dark).
- **The site path.** Under the masthead name sits the site's shared switcher,
  `<site-slot name="site-path">`, which site-shell fills from site-themes' app
  list: the row
  `Home  AI Digest  Quiz Room  Graph Notes  Election Atlas  Time Track` with
  Quiz Room marked, and below the quiz home the page's trail on its own line
  (`Quiz Room › History`). On portrait phones the row is one line that scrolls
  sideways. Each page passes its crumbs after "Quiz Room" (`History`, `Quiz`,
  `Attempt`, `Results`, `Admin`, `Admin / Edit set`, `View`, `Sign in`). A
  client-side move keeps the row as composed and redraws only the trail.
  Without site-shell the slot stays empty.
- The masthead name "The Quiz Room" is a placeholder. **(my call)**
- **Sketch-only, must not ship:** the "Spark, not the product…" note, the
  sample data, the 60-second demo timer and its scaled amber/red thresholds,
  and the `#play`/`#results` screenshot hooks.

| Page | What's on it |
|---|---|
| `/quiz` | Topics as numbered section heads (`01 RAG`). Under each topic, a small sub-head per subtopic, with whole-topic sets first, then cards. Each card shows the set's name (`Embeddings and vector space · Set 1`), chips for difficulty, **Scenario**, **"15 min" or "Untimed"** and question count, and your last score (`Last: 12 / 20 so far` while a written answer of it has no mark). A card with an attempt in progress shows **Resume** with the time left. |
| `/quiz/set?id=` | Intro: rules, time limit, attempts left. **"The timer starts when you press Start."** A set with no choice questions drops the choice-only rules (more than one correct answer, the marking rule) and says its answers are written and AI-marked out of 4, never below 0; a mixed set gives the choice marking rule, then the written one. When the set has written questions and AI marking is not available right now, a notice under the rules says which it is (not set up, paused, or a limit reached) and that the quiz can still be taken; it shows before Start and before Resume and blocks neither (ADR 0031). |
| `/quiz/play?attempt=` | The quiz itself (below). |
| `/quiz/results?attempt=` | The attempt's scoring rule as a small line under the quiz name (`Scoring: negative marking`; left out when nothing is marked), then the score, the percentage (*Percent*) and an *Unanswered* count of every question left blank (a written one too: it scores 0, never less), then a per-question review (if `reveal_answers`): each option marked *your pick ✓*, *your pick ✗*, *missed*. A subjective question is tagged *AI-marked · 3/4* (or, without a mark, which of five statuses it is in: *Being marked*, *AI marking not set up*, *Marking paused*, *Marking limit reached* or *Couldn't be marked*, each `· –/4` and with a sentence under the answer; or *Blank · 0/4*; *Flagged for review · 0/4* on an answer an earlier version flagged; *Not marked* on an attempt started before marking) and shows the typed answer, the evaluator's feedback, then its model answer. Long feedback shows its first lines (4, on a phone 6) with **Show more** under it, and opened shows all of it with **Show less**; short feedback has no control, and "long" is measured at the reader's own width (ADR 0034). While any answer awaits or couldn't be marked, the score is labelled *Score so far* and a short note says how many answers are in each status. An answer that couldn't be marked has **Retry marking** under it with the tries left (`5 tries left today`); when they are used up it says so and when they return, in the reader's own time; a retry that cannot run now (not set up, paused, limit reached) says so and that no try was used; an answer too long to send says so and has no button (ADR 0032). On a phone an option's *your pick* tag is under its text. Marks and the score change in place as they arrive: the page asks the read-only `GET /attempts/{id}/marking` every 5 seconds while an answer is being marked and once a minute otherwise, not at all in a hidden tab, and stops when nothing is left to wait for; it never reloads (ADR 0031). Explanation underneath. Header says **"Time's up — auto-submitted"** when expired. |
| `/quiz/history` | Your attempts. A score that is not final says so and why, in two lines: `12 / 20 so far`, and under it `2 awaiting · 1 couldn't be marked` (a narrow cell breaks between the two counts, never inside one). An attempt with an answer that can be retried now has **Retry marking** under that: one press retries each such answer once and opens the attempt's results (ADR 0032). A table; up to 768 px each attempt is a block instead, so the quiz name, status and score read together, and nothing scrolls sideways from 320 px up. |
| `/quiz/admin` | (phase 2) import, publish, attempts table. Each set's visibility shows under its status, with an eye toggle among the actions; the editor has the same choice. The editor saves only what was changed on the page: each changed question with the version it read, and the set's revision only when a setting changed or a question was added or removed. Two people editing different questions both save. If a question it changed was changed elsewhere in the meantime it names that question, marks it, keeps what was typed and saves nothing; the same, without a question to name, when a whole-quiz change meets any other write (ADR 0015, ADR 0024). |
| `/quiz/admin/evaluators` | Admin only: the keys (provider, label, last four characters, status: ready, out of credit, refused or unreadable; **Check now**; Replace; Remove; an optional read-only billing credential for Bedrock or Azure), the ordered "Provider · key · model" entries that mark written answers, each with its spend this month, an optional monthly cap ("$X left of cap"), the provider's own budget figure where it has one, and, while its model endpoint is paused, why and until when; the counts of answers awaiting and of answers that couldn't be marked, with their reasons, and of answers an earlier version flagged; **Re-run awaiting evaluations**, which takes both; and a list of each answer that couldn't be marked, across takers (quiz, question, taker, since when, the stored reason, calls made), each with **Retry marking**, which has no daily limit (ADR 0032); an answer too long to send keeps its reason and has no button (ADR 0033). |
| `/quiz/view?id=` | **View**, for anyone: the results layout with every score removed. A subjective question is tagged *Written*. Correct options marked *correct*, a subjective question's model answer and explanations shown (all only if `reveal_answers`). Stats are questions, minutes and correct options. Signed out, its foot repeats *Sign up · coming soon*. |
| `/quiz/signin` | A protected page whose only job is to be reached: Access signs the reader in on the way, then it returns them to `/quiz`. |
| `/quiz/release-notes` | **Release notes**, for anyone: what has changed in the Quiz Room, newest first, in blocks headed by version (`v1.0.0 · 30 December 2026`), then one block, `Before v1.0.0`, for everything from before versions; under them, when they were last updated, and **Back to quizzes**. On a wide screen a block's heading stands beside its lines; under 40rem it stands above them. The page is built saying *No release notes yet.*; the frontend Worker writes the notes in from its environment's key-value store as it serves the page, and React leaves them where they are (ADR 0038). The quiz home links it at its foot, *Release notes*, with a plain link. |

Under the masthead of `/quiz`, `/quiz/history` and `/quiz/results`, a signed-in reader sees a **banner** for each alert the app has raised about their own quizzes while its problem stands ([ADR 0033](adr/0033-a-quizs-taker-is-told-once-by-email-and-banner-when-marking-stops-or-an-answer-couldnt-be-marked.md)): *Marking paused* or *Couldn't be marked*, how many answers of which quiz, **See your results** and **Dismiss**. A quiz's own results page leaves out the banners about that quiz. The banner goes by itself once the problem is over; a page asks again every minute only while it shows one and for five minutes after, so one that belongs back comes back without a reload.

**Signed out.** `/quiz` and `/quiz/view` are open to anyone once Access bypasses
them (a separate change; until then they stay behind sign-in). So is
`/quiz/release-notes`, by one more destination on the same Access application
(deploy §A.9); it shows the same notes to everyone, with *Sign in* in the masthead
for a signed-out visitor. The home page
tells the two states apart from `GET /me`: `200` is today's page; an Access
redirect (`opaqueredirect`) is a signed-out visitor, who gets the public
catalogue, each card with a disabled *Sign up · coming soon* and a *View* button,
and *Sign in* in the masthead in place of History and Sign out; a real `401` is an
expired session, as on every other page.

**Visibility** (per set, set by its editors, default `public`). Public: signed-out
visitors can View it and signed-in solvers take it. Private: absent from the public
routes and from solvers' `/topics`, and only admins can start it. It applies to
published sets; a draft stays hidden either way. Turning a set private refuses new
attempts only: an open attempt keeps its card in that solver's `/topics`, still
resumes and submits, and finished results and history stay.

### The play screen

- **Sticky top bar**: set title · progress `7 / 20 answered` · timer
  (`MM:SS`; hidden for untimed sets). The timer turns amber under 5 min and
  red under 1 min.
- **One question per screen**, with a **question navigator** grid (answered /
  unanswered / current) that jumps anywhere. **(my call)**: easier on long
  sets than one scrolling page.
- **Options are rendered from the array, whatever its length.** Letters come
  from position: A…Z, then AA, AB… (spreadsheet-style), so N > 26 still works.
  Number keys `1–9` toggle options.
- **Every choice question uses checkboxes and says "Select all that apply" (my
  call).** Using radio buttons for single-answer questions would give away
  how many answers are correct. If you'd rather tell solvers "pick 1", it's a
  per-set flag later.
- **A subjective question is a text box** ("Write your answer · AI-marked out of 4, never below 0"),
  up to ten times as many characters as its model answer (at least 300, at most
  10,000; ADR 0010), with a counter always under it. It is answered
  once its text is more than whitespace. The number and arrow shortcuts stand
  down while the reader types in it.
- **Autosave** each answer (debounced ~400 ms) with a quiet "Saved" tick. No
  correctness signal of any kind.
- **Submit** opens a confirm dialog: *"You've answered 18 of 20. 2 unanswered
  (Q4, Q11). Once submitted you can't change answers."* → **Submit** /
  **Keep going**. A blank subjective question is not counted as unanswered:
  the dialog names it separately, as scoring 0 but never costing marks.
- **At 00:00**: inputs lock, a "Time's up" overlay shows for ~1.5 s, then it
  redirects to results. Refreshing the page mid-quiz resumes with the same
  deadline.
- After a finished attempt, `/quiz/play?attempt=` redirects to results, so the
  back button can't reopen the quiz.

---

## 6. Repo layout

```
quiz-app/
├── backend/        Python Worker (above)
├── frontend/       Next.js static export + worker.js + wrangler.jsonc
├── design/         sparks.html, mockups
├── docs/design.md  this file
├── preprod/        what the pre-prod copy of the database keeps and replaces (ADR 0036)
└── .github/workflows/   tests, the pre-prod deploy and the release (deploy.md §E)
```

## 7. Deploy checklist (once built)

1. `npx wrangler d1 create quiz-app --location apac` and put its id in
   `backend/wrangler.jsonc`.
2. `npx wrangler d1 migrations apply quiz-app --remote`
3. `uv run pywrangler deploy` (backend: route `akshayprabhakant.com/quiz/api/*`)
4. Frontend: `next build` then `wrangler deploy` (route `…/quiz*`, see §2)
5. Zero Trust → Access → add an application for `akshayprabhakant.com/quiz`
   and `/quiz/*`, with a One-time PIN policy, Include → Emails → the invite list.
6. `curl -I https://akshayprabhakant.com/quiz` should return a 302 to the
   Access login. The archive at `/chat-archives` should still be public.
