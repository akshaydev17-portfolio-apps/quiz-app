# 35. The guide suggests a time limit from the finished set's written and choice questions: 3 minutes and 30 seconds each

Status: Accepted
Date: 2026-12-25

## Context

The owner asked whether the quiz MCP server, when it writes a quiz, "is able to suggest
an apt timer value for the quiz and then even use that timer value when the quiz is
being uploaded via an mcp tool onto the DB", and then gave the values: "3 minutes per
written ans and 30s per choice type question".

What `main` did at 138c664:

- **The upload already carried the limit.** `upload_quiz` sends the file's own payload,
  `time_limit_minutes` included, and the app stores it (`quiz.IMPORT_FIELDS`, and
  `test_what_is_sent_is_the_files_own_payload`). Nothing needed to change for a limit in
  the file to reach the set.
- **The guide's rule ignored the kind of question.** Step 1 of `quiz_authoring_guide`
  ("Time pressure?") asked the person for seconds per question, default 45 in a range of
  30 to 45, and set `time_limit_minutes = ceil(count × seconds / 60)`. A written
  question, which is typed and marked out of 4 by the AI evaluator
  ([ADR 0010](0010-subjective-answers-are-marked-by-an-evaluator.md)), got the same 45
  seconds as ticking options. A default set of 10 questions with 2 written was given 8
  minutes.
- **The rule was applied to the planned count**, in step 1, before a question was
  written. The self-audit and the critic pass (steps 4 and 5) can change how many
  questions a set has and how many are written.
- **The guide's example file did not follow its own rule**: 2 questions and
  `"time_limit_minutes": 15`.
- **`upload_quiz` did not say what limit the set got.**

## Decision

- **The suggested limit is 180 seconds for each written question plus 30 seconds for
  each choice question, rounded up to whole minutes**:
  `time_limit_minutes = ceil((180 × written + 30 × choice) / 60)`. Ten questions with 2
  written is 600 seconds, so 10 minutes. It replaces the flat 45 seconds and its range.
- **It is worked out from the finished file.** A question is written when its `type` is
  `subjective`, and choice otherwise. The model sets it when it writes the set (step 3)
  and works it out again if step 4 or 5 changed the counts.
- **The model writes it to `time_limit_minutes` in the file**, so the file the person
  reviews and the file that is uploaded carry it.
- **The person is told before any upload**: the minutes and how they were reached, and
  that they can name another limit or have the set untimed. That is part of the
  hand-over (step 7). The description of `upload_quiz` says the same.
- **The hand-over ends the model's turn**, even when one request asked for the quiz and
  its upload; the upload (step 8) follows the person's answer. When the person already
  set the limit, or asked for untimed, the upload goes straight on.
- **What the person says wins.** A limit named in the request or afterwards is written
  instead, and "untimed" leaves the field out.
- **The guide no longer asks about time in step 1.** The suggestion is stated once, in
  the hand-over, not asked for separately.
- **The guide's example file carries 4 minutes**: its one choice and one written
  question make 210 seconds. A test parses the example out of the guide and holds it to
  the rule.
- **`upload_quiz` returns `time_limit_minutes`**, the limit the app holds for the new
  set after the upload, `null` for untimed. It is read from the set, not copied from
  the file. It is left out when the read back fails, as the other fields of the set are.
- **The rule lives in the guide only.** The server computes nothing and refuses nothing:
  a file with any positive limit, or none, validates and uploads as before.

### Release

This is quiz-tools 0.8.1: no tool is added, and what the guide and one tool say changes
([ADR 0026](0026-the-plugin-is-released-with-every-batch-of-tools.md): a change to what
is already there raises the third number). The four version files are raised together.

## Consequences

- A set written under the guide is timed by default, and the default is longer than
  before for a set with written questions (10 minutes against 8 for 10 questions with 2
  written) and shorter for a set of choice questions only (5 minutes against 8 for 10).
- A model follows the rule or does not: nothing checks that a file's limit is the
  suggested one, because the person's own number has to be allowed and the server cannot
  tell the two apart.
- The rule is not among the short list of rules in the server's instructions. Those are
  held under 4,096 characters, which is what Claude Code shows of them
  (`INSTRUCTIONS_LIMIT`), and were at 4,084. The guide is read before any writing, and
  `upload_quiz` is refused until it has been called
  ([ADR 0012](0012-authoring-moves-from-two-skills-to-an-mcp-server.md)).
- Sets already in the app keep the limit they have. `set_time_limit` changes one
  ([ADR 0025](0025-the-edit-tools-send-one-save-route-in-four-shapes.md)).
- An installed copy gets this with `claude plugin marketplace update quiz-app`, then
  `claude plugin update quiz-tools@quiz-app`, and a new session (ADR 0026).

## Alternatives rejected

- **Computing the limit in the server**, in `validate_quiz` or `upload_quiz`, and
  writing or enforcing it there. Rejected: the person's own limit and "untimed" must
  pass, so the server could only suggest, which the guide already does; and a missing
  limit must not become an error.
- **Keeping the question in step 1.** Rejected: the suggestion depends on the finished
  set, and a default that is stated costs the person no round of answers.
- **Telling the person and uploading in the same turn.** Tried with real models: a
  message sent on the way to the `upload_quiz` call was left out, lost the limit or how
  it was reached, or came as a thinking block, which a person may not be shown. Stronger
  wording in the guide, in `validate_quiz`'s answer and as an `upload_quiz` argument did
  not change that.
- **A limit for each question.** Not asked for. The app times a whole attempt.

## Evidence

Offline, against the real API over SQLite (`tools/server/tests`, in CI):

- `test_guide.py`: the guide states the rule and each sum it works through is the rule
  applied to the counts it names; it has the limit counted in the finished file, written
  to the file and told before the upload step; the example file's limit is the rule
  applied to the example's own questions, and the example validates; the flat 45 seconds
  is gone.
- `test_writes.py`, `test_the_files_time_limit_is_the_limit_of_the_set_the_upload_makes`:
  a file's `time_limit_minutes` (7, `null`, or absent) is what is sent, what the app
  stores, what `upload_quiz` returns and what a solver is shown for the published set.

With real models (headless Claude Code sessions, Sonnet and Opus, against the local app):
in 5 of 5 sessions that asked for a quiz and its upload in one request, the model stated
the limit and how it was reached, ended its turn, and uploaded after the answer; a limit
changed to 12 minutes and a change to untimed were what the app stored. A sixth request
that named 25 minutes was uploaded without a stop.

Not run: nothing was uploaded to the live app.
