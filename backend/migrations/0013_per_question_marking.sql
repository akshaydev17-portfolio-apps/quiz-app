-- 0013 — written answers are marked one model call per question, at most five calls at a
-- time per model endpoint (ADR 0029, which replaces ADR 0010's one bundled call).
--
-- Two added columns and one index. Nothing that exists is dropped or rewritten: no
-- answer, mark, attempt or ledger row changes.
--
--   attempt_text_marks.tries
--       How many model calls have been made for this answer since this column existed:
--       one per call, counted when the call is reserved, so a call the Worker was cut off
--       in still counts. Every existing row reads 0: calls made before this migration were
--       one per attempt, not per answer, and are not counted here.
--
--   evaluation_calls.endpoint
--       The model endpoint the call went to: the model and the URL its calls are sent to
--       (`evaluators.model_endpoint`). A row with no outcome yet is a call in flight, and
--       that is the cap: a call is reserved only while fewer than five rows of its
--       endpoint are unsettled and younger than the lease (`evaluation.SLOT_LEASE_MS`).
--       Existing rows keep NULL and are never counted.
--
-- The partial index holds only calls in flight, a handful of rows at most, so the cap's
-- count never scans the ledger.
--
-- Rollback: redeploy the previous Worker. It names every column it writes, so `tries`
-- takes its default and `endpoint` stays NULL; it reads neither.
-- The columns and the index can stay in place, unused. Nothing has to be undone in D1.

ALTER TABLE attempt_text_marks ADD COLUMN tries INTEGER NOT NULL DEFAULT 0 CHECK (tries >= 0);

ALTER TABLE evaluation_calls ADD COLUMN endpoint TEXT;

CREATE INDEX idx_evaluation_calls_in_flight ON evaluation_calls(endpoint, created_at) WHERE outcome IS NULL;
