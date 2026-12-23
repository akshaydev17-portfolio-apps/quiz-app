-- 0014 — written answers are marked in the background and recover by themselves
-- (ADR 0030): a sweep every minute, a head start after the submit response.
--
-- Five added columns, one new table and two indexes. Nothing that exists is dropped or
-- rewritten: no answer, mark, attempt or ledger row changes.
--
--   attempt_text_marks.next_try_at
--       When background marking may next try this answer. NULL means now, so every answer
--       that was already awaiting when this migration ran is due at once, with no row
--       changed. A claim sets it to the time of the claim; an earlier time or NULL under a
--       claim says the answer was woken while it was held (a key, an entry or a cap was
--       saved, or a key works again). Set when an answer is handed back: to the end of an endpoint's pause, to
--       a growing wait after a failed call, or about an hour ahead when nothing can take
--       the call (no entry, a cap reached, a marked key, a daily limit).
--
--   attempt_text_marks.bad_replies
--       Model replies for this answer that could not be used: the model declined, the
--       reply was cut off, or it held no valid verdict. The third one sets failed_at.
--
--   attempt_text_marks.lost_calls
--       Calls for this answer that brought no usable response and may be its own doing: a
--       timeout, an unreadable body, or a refusal of the request itself (400, 413, 422).
--       The sixth one sets failed_at.
--
--   attempt_text_marks.cut_offs
--       Runs that claimed the answer and never finished. Never a reason to give up: it only
--       lengthens the wait before the next such claim may be taken over (3, 6, 12, 24, 48,
--       then 60 minutes).
--
--   attempt_text_marks.failed_at
--       Set when the answer "couldn't be marked". Its status stays 'awaiting' (the status
--       CHECK cannot gain a value without rebuilding the table) and its award stays 0 with
--       no level: it is never scored 0 as a mark. Background marking leaves it alone; an
--       admin re-run clears it and starts its counts again, and saving a key or an entry,
--       or a check that passes, does so for an answer that failed for its lost_calls.
--
--   evaluation_endpoints
--       One row per model endpoint that has failed (`evaluators.model_endpoint`): until
--       when it is paused, why, how many failures in a row, and since when. A paused
--       endpoint takes no marking call from anyone; one that has failed takes one call at
--       a time until one succeeds. No row means the endpoint is healthy.
--
-- idx_attempt_text_marks_due holds only answers background marking may still try, by when,
-- so the sweep's every-minute question "is anything due?" reads no row when nothing is.
-- It leads with status, a constant within the index, so that SQLite's planner prefers it
-- to idx_attempt_text_marks_status without being told to (test_marking_recovery checks the
-- plan). idx_attempt_text_marks_claim holds only the answers a run holds at this moment.
--
-- Background calls are written to the ledger with trigger 'submit': that CHECK cannot gain
-- a value either.
--
-- Rollback: revert the Worker and deploy it; its wrangler.jsonc carries "crons": [], which
-- removes the every-minute trigger (a config with no "triggers" block would leave it
-- running, ADR 0028). The previous Worker names every column it writes, so the new ones
-- take their defaults; it reads none of them. To it an answer with failed_at set is an
-- awaiting answer, which a submit or an admin re-run would send again. The columns, the
-- table and the indexes can stay in place, unused. Nothing has to be undone in D1.

ALTER TABLE attempt_text_marks ADD COLUMN next_try_at INTEGER;

ALTER TABLE attempt_text_marks ADD COLUMN bad_replies INTEGER NOT NULL DEFAULT 0 CHECK (bad_replies >= 0);

ALTER TABLE attempt_text_marks ADD COLUMN lost_calls INTEGER NOT NULL DEFAULT 0 CHECK (lost_calls >= 0);

ALTER TABLE attempt_text_marks ADD COLUMN cut_offs INTEGER NOT NULL DEFAULT 0 CHECK (cut_offs >= 0);

ALTER TABLE attempt_text_marks ADD COLUMN failed_at INTEGER;

CREATE TABLE evaluation_endpoints (
  endpoint       TEXT PRIMARY KEY,
  paused_until   INTEGER,
  reason         TEXT,
  streak         INTEGER NOT NULL DEFAULT 0 CHECK (streak >= 0),
  failing_since  INTEGER,
  updated_at     INTEGER NOT NULL
);

CREATE INDEX idx_attempt_text_marks_due ON attempt_text_marks(status, next_try_at)
  WHERE status = 'awaiting' AND failed_at IS NULL;

CREATE INDEX idx_attempt_text_marks_claim ON attempt_text_marks(claim) WHERE claim IS NOT NULL;
