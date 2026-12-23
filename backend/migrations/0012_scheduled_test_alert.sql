-- The scheduled test alert: one row that says the Worker's scheduled job has sent its one
-- test email, or tried to (ADR 0027).
--
-- The job runs on every cron tick and after every deploy, and the test must go out once
-- and never again. So a tick first claims this row, and only the tick whose insert made
-- it goes on to send. The table can hold one row only (id is always 1), so a second claim
-- writes nothing however the ticks interleave. The row is written before the send: a
-- send whose outcome could not be recorded is then seen as started and is not repeated.
--
--   send_id      the id the Worker made for this send; the email carries it in its
--                subject and body, so the email and this row can be matched
--   started_at   when the tick claimed the test, in epoch ms: the time the email states
--   outcome      'accepted' (Cloudflare took the message; not proof of delivery),
--                'failed', or NULL while the send has no recorded outcome
--   finished_at  when the outcome was recorded
--   message_id   what Cloudflare returned for an accepted message
--   error        the exact failure text of a failed one
--
-- The recipient has no column: it is read from the ADMIN_EMAILS secret at send time. The
-- failure text in error is kept exactly as given, so it may contain that address.
--
-- Additive, one statement: a new table, and no existing table, row or index is touched.
-- A Worker that does not know this table never reads it. Rolling back the Worker leaves
-- it in place, unused.
CREATE TABLE scheduled_test_alert (
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  send_id     TEXT NOT NULL,
  started_at  INTEGER NOT NULL,
  outcome     TEXT CHECK (outcome IN ('accepted', 'failed')),
  finished_at INTEGER,
  message_id  TEXT,
  error       TEXT,
  CHECK ((outcome IS NULL) = (finished_at IS NULL))
);
