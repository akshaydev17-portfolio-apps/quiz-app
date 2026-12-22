# 0016. A set that changes group takes the next number there; the sets it leaves are not renumbered

**Status:** Accepted · 2026-12-22

## Context

A set's name is derived: `[subtopic] · [difficulty] · [Scenario] · Set {seq}`, unless a
typed `title` replaces it. `seq` is the set's number within its group, and a group is
(topic, subtopic, difficulty, style). The unique index `uq_quiz_sets_bucket_seq` keeps
two sets in one group from sharing a number. Import and clone assign the number as one
past the highest in the group.

An edit can change difficulty and style, which moves the set to another group. It never
touched `seq`. Two things followed, both reproduced as tests against the SQLite
stand-in:

- **Moving into a group where that number is taken crashed.** The database refused the
  update on the unique index, nothing caught it, and the editor would have seen a 500.
- **Moving into an empty group kept the old number.** The only set of its group could
  be named "Set 2".

All 34 public sets on the live site carried a typed title when this was written (the
public catalogue, read on 2026-12-22), so the number is rarely shown. The index applies
whether it is shown or not.

## Decision

- **A set that changes group takes the next number in the group it joins**: one past
  the highest `seq` there, within its own topic and subtopic. The first set of an empty
  group is Set 1.
- **A set that keeps its group keeps its number**, whatever else the edit changes, and
  whatever gaps lie below it.
- **The sets it leaves are not renumbered.** The group keeps a gap.
- **The number is taken in the statement that changes the group.** The `UPDATE` of the
  set row sets `seq` from a subquery over the destination group, inside the edit's one
  batch (ADR 0015). There is no read of the highest number followed by a separate
  write, so no other write can land between the two.
- **If the index is violated all the same, the answer is 409** with an error that says
  nothing was saved, and nothing is. It is never an unhandled error.
- Moving a set back to a group it left gives it a new number there, not its old one.

A group is only ever changed here by difficulty or style: an edit does not move a set
to another topic or subtopic. (A move does, by a route of its own, and follows the same
rules: ADR 0018.)

## Consequences

- Changing a set's difficulty or style in the editor always works, and the derived
  name stays truthful: no "Set 2" alone in its group.
- A derived name can change when the difficulty or style does, in its number as well
  as its label. A set with a typed title shows no difference.
- Gaps are permanent in the middle of a group and reusable at its top: import, clone
  and a move all take one past the highest, so a number vacated by the highest set is
  handed out again, and one vacated lower down is not.
- Attempts are unaffected. Each keeps the name ingredients, number included, that the
  set had when the attempt started (ADR 0005), so history shows the name the quiz had
  then.
- The 409 cannot be reached by two ordinary requests, because the number is read and
  taken in one statement. The tests reach it with a trigger that writes a rival row
  inside that statement. It is recognised by the index's name in the database's error
  text, which the SQLite stand-in and a local D1 both produce; production D1 was not
  run.
- Import and clone still read the next number and insert in separate calls. Two of
  them at once into one group can still collide on the index. That is unchanged and
  outside this decision.

## Alternatives rejected

- **Keep the number and refuse the edit when it is taken.** The author has no way to
  choose a number, so the refusal would have no remedy except trying another
  difficulty.
- **Keep the number whenever it happens to be free.** It is what produced "Set 2" as
  the only set of a group, and it makes the outcome depend on what else exists.
- **Take the lowest free number**, filling gaps. It hands a new set a number that
  finished attempts already show under an older set's name, and it is more SQL for a
  number that is rarely seen.
- **Renumber the sets left behind** to close the gap. That renames other quizzes
  because one was edited.
- **Read the next number first, then write it.** Simpler SQL, but another write can
  take the number in between, which makes the 409 an ordinary event instead of a
  guard.
