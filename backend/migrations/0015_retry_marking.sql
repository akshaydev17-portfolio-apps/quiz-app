-- 0015 — a taker may ask for an answer that "couldn't be marked" to be marked again, five
-- times a day for each answer, and an admin may for any such answer (ADR 0032).
--
-- Two added columns. Nothing that exists is dropped or rewritten: no answer, mark, attempt
-- or ledger row changes.
--
--   attempt_text_marks.retry_day
--       The UTC day (YYYY-MM-DD) of the taker's last retry of this answer that the server
--       accepted. NULL: never retried by its taker.
--
--   attempt_text_marks.retry_count
--       How many retries of this answer its taker has had accepted on retry_day. On any
--       other day it counts for nothing: the first retry of a new day sets it to 1. Both
--       are written by the one statement that makes the answer wait again
--       (D1EvaluationRepository.retry), so a refused retry counts nothing. An admin's
--       retry writes neither.
--
-- A retry writes no new kind of state. It sets the answer back to what an answer waiting
-- for its first call is (failed_at NULL, bad_replies and lost_calls 0, next_try_at NULL),
-- and background marking takes it from there as it takes any other (ADR 0030).
--
-- No index is added. The admin's list of the answers that "couldn't be marked" reads the
-- rows with status 'awaiting' through idx_attempt_text_marks_status (0009): those are the
-- answers without a mark, a handful beside the marked ones.
--
-- Rollback: redeploy the previous Worker. It names every column it writes, so the new
-- ones keep their defaults; it reads neither. The columns can stay in place, unused. Nothing
-- has to be undone in D1.

ALTER TABLE attempt_text_marks ADD COLUMN retry_day TEXT;

ALTER TABLE attempt_text_marks ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0);
