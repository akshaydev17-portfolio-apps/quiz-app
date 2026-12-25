"""How to write a quiz set for the app, for a model that is about to (the ``quiz_authoring_guide`` tool).

The house rules for writing questions are instructions for the model, not something a
server can run, so the server serves them the way graph-notes serves ``about_graphs``:
one read-only tool returns the whole guide, and the server's instructions, which a
harness shows the model before any call, say to read it first and carry the rules that
matter most (docs/adr/0012).

A server cannot check that a model followed the rules, but it can see whether the model
was given them: ``GuideGate`` refuses the tools named in ``GUIDE_FIRST``, the ones that
put quiz content into the app, until the guide has been handed out.
"""

from __future__ import annotations

import threading

GUIDE_TOOL = "quiz_authoring_guide"

#: The tools that put quiz content into the app: a whole quiz file, a question in place of
#: another, a question added to a set. Each is refused until the guide has been called. A
#: tool registered under one of these names is held to this by the registration itself.
GUIDE_FIRST = frozenset({"upload_quiz", "replace_question", "add_question"})


class GuideNotRead(Exception):
    """A tool that writes quiz content was called before the guide; the message says what to do."""


class GuideGate:
    """Whether this server has handed out the guide yet.

    One per server. A stdio server is one process for one harness session, so "in this
    session" is "since this process started": a new session starts a new server, which
    has handed out nothing. It records that the guide was returned, which is all a server
    can know; it cannot tell whether the text is still in front of the model.
    """

    def __init__(self) -> None:
        self._handed_out = threading.Event()  # tools run on worker threads

    def handed_out(self) -> None:
        self._handed_out.set()

    def require(self, tool: str) -> None:
        """Raises ``GuideNotRead`` when ``tool`` is one of ``GUIDE_FIRST`` and the guide has not been called."""
        if tool in GUIDE_FIRST and not self._handed_out.is_set():
            raise GuideNotRead(
                f"{tool} puts quiz content into the app, and {GUIDE_TOOL} has not been called in this session. "
                f"Call {GUIDE_TOOL} first and hold the content to it (it is the house rules every question must "
                f"meet), then call {tool} again. Nothing was sent to the app.")

#: What the model is told before any call: read the guide before writing, validate before upload.
DIRECTIVE = (
    f"Before writing or rewriting any quiz or any question, call {GUIDE_TOOL} and follow it: it holds the steps "
    "and every craft rule with its check. Before any upload, run validate_quiz on the file and fix it until it is "
    "valid with no warnings."
)

#: The rules that matter most, short enough to be in front of the model always. The guide's
#: code section replaces rules 1 to 8, so what comes from those is listed for prose only.
ESSENTIALS = """\
The rules that matter most (the guide has every rule and how to check it).

For prose material only (notes, papers, docs). Code material follows the guide's "Code material" section instead, which replaces rules 1 to 8: there, exact outputs, exact lines and the codebase's own symbols are legal answers.
- Quiz the idea, not the document: test definitions, mechanisms, distinctions and tradeoffs, never the source's own labels, section numbers, lists or examples. The answer is derivable from the question, not recalled from the source.
- Solvable cold: someone who knows the field but has not read the source answers from the question's own text; gloss any term the source coined.
- Paraphrase: no exact figure, percentage or verbatim phrase as the only correct answer.
- Fresh scenarios: never transcribe a source example.
- Wrong options are traps, not giveaways: a neighbouring concept, a common misconception or a half-truth, never wrong on a technicality.
- Vary the difficulty (recall, identification, distinction) and the number of correct options (1, 2 or 3); the prompt never says how many are correct.
- Every explanation says why the right answer is right and why each wrong option is wrong.

For prose and code alike:
- About one question in five is written (AI-marked, worth 4): a prompt that bounds the answer, a complete model answer, and 2 to 4 key points that are its checkable essentials.
- Order-free: questions and options are shuffled, so no "All of the above", "option B" or "the previous question".
- Write the justification sidecar (two lines per question), check every question against every rule for its material, then have a fresh reviewer who has not seen the conversation judge each question, for at most two rounds."""

GUIDE = """\
# Writing a quiz set for the quiz app

Write a quiz-set JSON file, check it with the `validate_quiz` tool until it is valid with
no warnings, and hand the file over for review. Do **not** upload as part of writing:
uploading is a separate step, taken only when the person asks for it and only after
`validate_quiz` passes.

The material is either **prose** (notes, papers, docs: follow "The rules" below) or
**code** (a repo, a folder, or one flow/sub-flow within it: follow "Code material"
instead of the prose rules).

Rewriting or replacing a single question of an existing set is the same craft: the rules,
the justification entry and the critic's judgement apply to that question as they do to a
whole set.

## Steps

1. **Get the inputs the request didn't give.** Ask the person once, all questions
   together:
   - *Where should the file go?* Default `~/quiz-sets/`: scratch, outside the repository
     you are working in. If they pick a path inside that repository, confirm once before
     using it.
   - *Prose or code material?* Infer from the request (a repo URL, a directory of code
     files, "quiz this repo/flow" → code); ask only when unclear. Default prose.
   - *Who must be able to solve it?* Options in "The audience"; default `domain`.
   - *How many questions?* Default 10.
   - *How many written answers?* Do not ask: by default about one question in five is
     written (subjective, AI-marked), rounded, at least 1: 2 in a 10-question set, 1 in a
     5-question set. Use another share, or none, only when the request asks for it.
   - *Time limit?* Do not ask: by default the set is timed, and the limit is worked out
     from the finished set by "The time limit". Use another limit, or leave the set
     untimed, only when the request or the person says so.
   Skip any question the request already answered; if the person says "doesn't matter",
   take the defaults.
   Completion: destination, material kind, audience, count, written share, and time limit known.
2. **Read the source material.**
   - Prose: extract the ideas worth quizzing (the concepts a reader must retain), not the
     document's own examples or layout.
   - Code: trace the code and build the flow map; follow "Code material".
   Completion: the ideas (or the flow) to quiz are identified.
3. **Write the set** to the chosen destination, and alongside it the justification
   sidecar, `<basename>.justification.md`, one entry per question as in "The
   justification sidecar". Mix the written questions in by rule 13.
   Completion: a `.json` file exists there with the asked count and written share, and
   the sidecar has one entry per question.
   Then set `time_limit_minutes` in the file by "The time limit". If step 4 or 5 changes
   how many questions the set has, or how many of them are written, work it out again
   before step 6.
4. **Self-audit: the craft gate.** Run every rule's check in "The rules" (prose) or "Code
   material" (code) against every question; rewrite each violation. The validator in
   step 6 checks only the schema, never the craft: this step is where craft is enforced.
   Completion: every check passes for every question.
5. **Critic pass: a fresh pair of eyes, then revise.** Spawn a fresh subagent (a new
   agent with its own context) that has not seen this conversation. Give it the source
   material, the governing rules ("The rules" for prose, "Code material" for code), the
   quiz JSON, and the justification sidecar. It judges each question: does its
   justification hold (not source-locked, or load-bearing for code) and is it
   self-explanatory? For a written question it also checks the three things the AI
   evaluator depends on: the prompt bounds the answer (how much, and of what), the model
   answer alone fully answers it, and the key points are the model answer's essentials
   with nothing extra, so a level-4 answer is one that makes every key point ("Written
   questions"). It returns a per-question verdict (pass, or fail with a one-line reason)
   and must not edit. Rewrite only the failing questions and their sidecar entries, then
   re-run the critic. Stop early when a pass comes back clean; if a question is still
   failing after 2 critic rounds, stop and hand that question to the person for a call:
   do not loop a third time.
   Completion: a clean critic pass, or 2 rounds run and any stragglers reported.
6. **Validate** the mechanics: call `validate_quiz` with the file's path.
   Completion: it returns `valid: true` with an empty `warnings` list. If it returns
   `valid: false`, fix everything in `errors` and run it again; a warning (a written
   question without key points, or written questions bunched at the end with shuffle off)
   is house style, so fix it too.
7. **Hand the file over**: report the path, the audience, the settings (difficulty, time
   limit, scoring), and how many questions are written. Say the time limit as "The time
   limit" has it: the minutes, how they were reached, and that the person can change them
   or have the set untimed. End your turn with this report, even when the request also
   asked for the upload: a note sent on the way to a tool call may not reach the person.
   If it did ask, say the upload follows on their word. Only when the person has already
   set the limit themselves (named one, or asked for untimed) and has asked for the
   upload, go straight on to step 8.
   Completion: your turn has ended on the report, or the limit is the person's own.
8. **Upload, only if the person asked for it**: once they have seen the limit and
   answered, put any change they make to it in the file and validate again. Then
   `upload_quiz` takes the file's path and adds it to the app as a draft.

## The audience

Every question must be solvable **cold**: a solver who meets the audience and has not
read this source can answer from the question text alone.

- `domain` (default): knows the topic's working concepts; the source's own vocabulary is
  private to its author and must be glossed (rule 3).
- `studied`: has studied this exact material; its vocabulary is allowed, but gloss option
  labels anyway (rule 3).
- `general`: no assumed background; prompts teach what they test.
- `drill`: the learner drilling exact recall of a codebase's structure; bare symbols,
  exact outputs, and exact lines are the point. Code only; see "Code material" for the
  rules it swaps in.

Vocabulary is the only thing the audience widens, for prose. The source's scaffolding
(rule 1) and exact figures (rule 2) are off-limits for every prose audience. For code
under `drill`, the system's own structure is the answer key.

## The time limit

A set is timed unless the person says otherwise. The limit is a suggestion: what the
person says wins.

- **The suggested limit** is 180 seconds for each written question plus 30 seconds for
  each choice question, rounded up to whole minutes:
  `time_limit_minutes = ceil((180 × written + 30 × choice) / 60)`. A set of 10 questions
  with 2 written is 2 × 180 + 8 × 30 = 600 seconds, so 10 minutes; one of 5 questions
  with 1 written is 180 + 4 × 30 = 300 seconds, so 5 minutes; one of 3 choice questions
  is 90 seconds, so 2 minutes.
- **Count the questions in the finished file**, not the count that was planned: a
  question is written when its `type` is `subjective`, and choice otherwise.
- **Write the result to `time_limit_minutes`** in the file. `upload_quiz` sends the file
  as it is, so the set gets the limit the file carries.
- **Tell the person before any upload**: the minutes and how they were reached ("10
  minutes: 2 written at 3 minutes each, 8 choice at 30 seconds each"), and that they can
  name another limit or have the set untimed. This is part of the hand-over (step 7),
  which ends your turn, so a suggested limit is always seen before the upload. Do not add
  a separate round of asking for a limit.
- **What the person says wins.** If the request or the person names a limit, write that
  number instead; if they want the set untimed, leave `time_limit_minutes` out. Run
  `validate_quiz` again after changing the file.

## The justification sidecar

Alongside the quiz, write `<basename>.justification.md`: one entry per question, two
lines:

```markdown
## Q2 — <one-line title>
- **Not source-locked:** why the answer is derivable — no private vocabulary,
  no scaffolding, no document figure, and no recall of the source's own
  list/criterion/prescription.
- **Self-explanatory:** why the prompt gives enough to reason from, and every
  option defines what it names — no bare labels, no slogan the solver must
  already know.
```

A question whose first line cannot be written honestly fails rule 1: it is a recall of
the source, not a quiz of the idea. For code quizzes the first line is reworded to *why
is this hop/answer load-bearing?* (see "Code material").

## The rules — each rule is also its check (prose)

Prose material. For code, follow "Code material" instead of rules 1–8; rules 9–13
(right-size, scoring, justification, order, written mix) apply to both.

1. **Quiz the idea, not the document.** Test definitions, mechanisms, distinctions,
   tradeoffs. Name concepts by what they mean, never by where the source filed them: no
   "class 7", "M12", section numbers. The answer must be derivable, not a recall of the
   source's own list, checklist, or criterion.
   Check: prompt and answer speak in meanings, not the source's scaffolding; the answer
   is derivable from the question, not recited from the source.
2. **Paraphrase.** A question whose only correct answer is an exact figure, percentage,
   or verbatim phrase tests recitation, not understanding. For "roughly 80% of failures
   are harness problems", quiz the claim (its direction, mechanism, consequence), not
   the number.
   Check: the correct answer is still correct reworded; no exact figure is the answer.
3. **Solvable cold.** Prompt and every option must be decidable from their own text
   under the audience. A concept the source names privately gets a gloss: "Sycophancy —
   the verdict flips when a preference is asserted first".
   Check: a solver meeting the audience answers from the question text alone.
4. **Fresh scenarios.** The source supplies ideas; the quiz re-instantiates them in
   scenarios of its own.
   Check: no prompt is a transcription of a source example.
5. **Traps, not giveaways.** A wrong option is a neighboring concept, a common
   misconception, or a half-truth, eliminable only by knowing the material.
   Check: eliminating any wrong option requires knowing the material.
6. **Varied difficulty.** Recall (name the class/mechanism/definition: a concept, never
   a figure), identification (scenario → "which is this?"), distinction (tell two
   neighboring concepts apart). All three bands appear.
   Check: all three bands present; recall questions name concepts only.
7. **Varied, hidden correct count.** Some questions have 1 correct, some 2, some 3; the
   prompt never reveals how many ("Select all that apply" stays honest). Prefer
   multi-correct for "which classes/layers/signatures does X involve": real incidents
   are combinations.
   Check: counts vary across the set; no prompt tips the count.
8. **Teach in the explanation.** Why the right answer is right, and why each wrong
   option is wrong (or what it actually is).
   Check: the explanation covers the right answer and every wrong option.
9. **Right-size.** The asked count (default 10; 8–12 if no count was asked), about one
   in five of them written unless the request set another share.
   Check: the count matches, and so does the written share.
10. **Score fair.** Every choice question is marked +2 per correct option ticked, −1 per
    wrong one, −2 for a blank question, so its worth is 2 × its correct options. Keep
    wrong options plausible, not traps that only punish. A written question is worth 4:
    the AI evaluator marks the typed answer 0–4 against its model answer and key points,
    with partial credit, and it never goes below 0 (blank or wrong scores 0). Both count
    toward the score and the maximum.
    Check: no question has a wrong option that is wrong only on a technicality, and
    every written question can be marked fairly from its model answer and key points
    alone.
11. **Justify every question.** Each question has its two-line sidecar entry, and the
    "not source-locked" line is true: a question only the source's author could justify
    fails here.
    Check: every question has both lines; the first line holds.
12. **Order-free, or say so.** By default every attempt serves the questions in a fresh
    random order and shuffles the options inside each question. So prefer options that
    read correctly anywhere (no "All of the above", "None of the above", "Both A and B",
    "A and C", "the option above") and explanations that name options by what they say,
    never "the first option" or "option B". Prefer questions that stand alone, never
    "the previous question" or "Question 3". If a set truly needs either, set
    `"shuffle_options": false` (position-dependent options or explanations) or
    `"shuffle_questions": false` (cross-question references) in its JSON.
    Check: every option and explanation reads correctly in any option order, and every
    question in any question order, or the matching switch is false.
13. **Sprinkle the written questions in.** With `shuffle_questions` on (the default),
    every attempt serves the questions in a fresh order, so placement in the file does
    not matter. With it off, place the written questions spread through the set (for 2
    in 10, around positions 4 and 8), never bunched at the end. Pick for them the ideas
    best tested by explaining (a mechanism, a tradeoff, a "why"), and keep the rest
    choice questions.
    Check: the written share holds; with shuffle off, no run of written questions sits
    at the end.

## The shape of a quiz file

`validate_quiz` runs the app's own validator, so a file that passes it cannot be refused
for its shape on upload.

```json
{
  "topic": {"slug": "rag", "name": "RAG"},
  "subtopic": {"slug": "embeddings", "name": "Embeddings and vector space"},
  "difficulty": "medium",
  "style": "standard",
  "time_limit_minutes": 4,
  "scoring_policy": "all_or_nothing",
  "questions": [
    {"prompt": "…", "explanation": "…", "points": 1,
     "options": [{"body": "…", "correct": true}, {"body": "…", "correct": false}]},
    {"type": "subjective", "prompt": "…", "model_answer": "…",
     "key_points": ["…", "…"], "explanation": "…"}
  ]
}
```

- `topic` required: `slug` is lowercase letters/digits/hyphens, `name` non-empty.
- `subtopic` optional; omitted means a whole-topic set.
- `difficulty`: `easy` | `medium` | `hard`; `style`: `standard` (default) | `scenario`.
- `scoring_policy`: `all_or_nothing` (default) | `partial`. Accepted for older files but
  ignored: every attempt is marked +2 / −1 / −2 blank.
- `time_limit_minutes`, `max_attempts`: positive whole number, or omit (untimed / unlimited).
  Under this guide `time_limit_minutes` is set by "The time limit": the example's one
  choice and one written question make 210 seconds, so 4.
- `title`, `description`: optional text.
- `shuffle_questions`, `shuffle_options`, `reveal_answers`: booleans (defaults true, true, true).
  Turn a shuffle switch off only for the reason in rule 12.
- `visibility`: `public` (default: signed-out visitors can View it, signed-in solvers can take it)
  | `private` (only admins see and take it). Changeable later in the admin editor.
- `questions`: at least 1. Each has a `type`: `choice` (the default, may be omitted) or
  `subjective`.
  - **choice**: non-empty `prompt`, `points > 0` (default 1; stored but no longer weights
    marking), at least 2 `options`, at least 1 option with `correct: true`. `explanation`
    optional. No `model_answer`.
  - **subjective**: the solver types the answer into a text box, at most ten times as many
    characters as its `model_answer` (at least 300, at most 10,000).
    Non-empty `prompt` and a required, non-empty `model_answer`; `key_points` optional
    for the upload (1–6 short texts, each at most 300 characters) but always written
    under this guide; `explanation` optional. No `options` and no `points`: it is always
    worth 4, marked 0–4 by the AI evaluator against the model answer and key points,
    never below 0. `model_answer` is Markdown, shown on results and View when
    `reveal_answers` is true; the key points are the evaluator's rubric, never shown to
    solvers.

### Written questions

About one question in five is written (rule 9), chosen from the ideas best tested by
having the solver explain them. The prose rules still apply to the prompt: quiz the idea,
solvable cold, a fresh scenario, no exact figure as the answer. Rules 5 and 7 (traps,
hidden correct count) are about options, so they do not apply.

The AI evaluator marks a typed answer strictly, on five levels, and the level is the mark:
**4** every essential point stated precisely and correctly, and nothing wrong anywhere;
**3** the main point right, one secondary point missing; **2** some essentials right, an
important one missing; **1** one essential point stated specifically, the
main point missing; **0** wrong, irrelevant, contradicting the main point, vague or generic,
or blank. It credits correct answers in other words or by another valid route, ignores
spelling and length, gives nothing for hedging or an imprecise term, and takes at least a
level for every wrong statement. Write each question so that scale is easy to apply:

- **Ask for a bounded answer.** Say how much is wanted, and of what ("In two or three
  sentences: why …, and what it costs"), so the solver, the model answer and the key
  points aim at the same size. One question, not two hidden in one.
- **The model answer is the answer a strong solver would write**, complete enough to
  mark against: every point a full answer must make, in plain prose, nothing the prompt
  did not ask for. Never a stub ("see explanation"). Its length also sets the solver's
  room: a typed answer may be at most ten times as long (never under 300 characters), so
  a model answer cut shorter than a complete answer squeezes the solver.
- **Key points: 2 to 4 of them, the model answer's essentials.** Each is one checkable
  claim in plain words ("Each model learns its own vector space"), not a keyword or a
  topic ("vector spaces"). Together they are exactly a level-4 answer: drop one and the
  answer is a 3 or a 2. No point the prompt did not ask for, no example dressed as an
  essential, no two points that say the same thing.
- **The explanation**, if any, says why that answer is right or names the common wrong
  answer; it does not repeat the model answer.
- Check: the prompt bounds the answer; the model answer alone fully answers it; the key
  points are its essentials, each one checkable, and making all of them earns 4.

## Code material — quiz code, not just its README

Follow this instead of the prose rules when the material is **code**: a repo, a folder,
or one flow/sub-flow within it. The steps, the justification sidecar, and the rules that
apply to both (9–13) still apply; this section replaces rules 1–8 and the sidecar's "not
source-locked" line.

### Navigate the code

1. **Get the code.** Shallow-clone remote repos into a scratch directory (outside the
   repository you are working in); use the local checkout if it exists.
2. **Find the flow.** Read the README, then the entry point, then trace the main flow(s)
   across files. The quiz targets load-bearing calls, handoffs and branches, not file
   inventory.
3. **Honor the scope.** The person may scope to a sub-flow: a sub-agent, an endpoint, an
   action, or "the flow that serves X". Trace from that entry down to its leaves;
   questions stay inside the boundary. If the scope is ambiguous, render the flow map
   (below) and ask the person to pick the entry node.
4. **Skip noise.** Vendored code, lockfiles, generated artifacts, and tests, unless the
   person explicitly wants them.
5. **Size guard.** Too large to trace in one pass → ask the person to narrow, never
   silently sample.

### Build the flow map first (ground truth)

Before writing any flow question, write an explicit **flow map** to
`<name>.flow-map.md`: nodes (agents, tools, stages, endpoints), edges (calls, handoffs,
data, with branch conditions). Generate questions *from the map*; the critic verifies
every answer *against the map*. Ground truth lives in the map, not in memory. The map
doubles as the person's study aid.

### Question shapes

- **Trace-the-flow**: given an input or scenario, the sequence of components invoked, in
  order. Often multi-correct ("which of these happen, in order?").
- **Routing / attribution**: "given this user question, which agent or tool answers it?"
- **Next-hop / branch**: "after the intent is classified as X, what happens next?"
- **Handoff**: "what does the caller pass to the sub-agent, and what comes back?"
- **Data-flow**: "which artefact does stage A hand to stage B?"
- **Name-the-symbol**: "which tool/function/class does X" for the codebase's own
  vocabulary.
- **Trace-the-output**: a short, self-contained snippet (≤ ~15 lines) in the prompt; the
  correct option is the exact output. Resolvable by reading alone (no hidden state, no
  stdin, no network); state the language.
- **Complete-the-code**: 2–3 contiguous lines blanked (start, middle, or end). The blank
  must be load-bearing: removing it must be the only thing that distinguishes the
  correct option from the rest, and every wrong option must be compile-plausible (right
  shape, wrong behavior).

### Distractors (the trap, every time)

Draw every wrong option from an adjacent-but-real node or near-miss:

- **Flow:** a node that exists but is in the wrong order, the wrong branch, or a
  neighbouring sub-flow, never a node that does not exist.
- **Routing:** a sibling agent/tool in the same routing table.
- **Output:** mutation vs copy, shallow vs deep, integer vs float division, off-by-one,
  type coercion, exception vs return, empty vs singleton.
- **Completion:** wrong argument order, adjacent API name, missing
  `await`/`return`/`yield`, swapped variable, inverted condition, right call on the
  wrong object.
- **Symbol:** sibling symbol in the same module, deprecated alias, the inverse operation.

### The rule swap (drill)

For code under the `drill` audience, the prose rules' "derivable, not recited" test is
replaced by **load-bearing, not incidental**: quiz the hops, handoffs and branches a
solver must know to reason about the system, never filenames, constants, or line counts.
Under `domain`/`studied`, keep the glossing habit (gloss any symbol you use) but exact
outputs and exact lines remain legal: the exact answer is the point of code, not a
recited document figure.

### Formatting

- Fence all code in the prompt and every code-bearing option, with a language tag.
- Preserve indentation through JSON escaping; never re-indent to "save space".
- Keep the blank region contiguous; never blank more than ~3 lines; never put the
  deciding clue only in a comment.
- Single-correct for trace/completion questions; multi-correct for "which of these
  happen, in order?" and "which stages are involved".

### Justification sidecar (code reword)

The two lines stay; the first is reworded:

```markdown
## Q3 — <one-line title>
- **Load-bearing:** why this hop/handoff/branch/answer is something the solver
  must know to reason about the system — not a filename, constant, or line count.
- **Self-explanatory:** why the prompt gives enough to reason from, and every
  option defines what it names.
```
"""
