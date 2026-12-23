-- 0016 — a quiz's taker is told once, by email and by a banner, when its marking has
-- stopped or an answer of it couldn't be marked (ADR 0033).
--
-- Two new tables and one index. Nothing that exists is dropped or rewritten: no answer,
-- mark, attempt or ledger row changes.
--
--   marking_alerts
--       One row per quiz (attempt) and kind of problem: 'paused' (marking has stopped
--       before it finished the quiz) or 'could_not_be_marked' (an answer of it couldn't be
--       marked). The primary key is what makes an alert once-only: there can be one row
--       per quiz and kind, and its raised_at is written once.
--
--       noticed_at   when a scheduled run first saw the problem standing.
--       seen_at      the last scheduled run that saw it standing. A row not yet raised
--                    that has not been seen for a few minutes is deleted: the problem went
--                    away by itself, and nobody is told.
--       raised_at    when the alert was raised: set by the one guarded statement that
--                    claims it, before any email is sent. From then on the banner shows
--                    while the problem stands, and the row is never claimed again.
--       claim        the run that raised it, so that run can read back what it claimed.
--       mail         what the email came to: 'accepted' (Cloudflare took the message; never
--                    proof that it arrived), 'failed' (refused, or no answer in time) or
--                    'none' (this deployment has no email binding). NULL on a raised row:
--                    the run was cut off after the claim, so it is not known whether the
--                    message went out, and it is not sent again.
--       mail_at, message_id, failure
--                    when that was recorded, the id Cloudflare gave an accepted message,
--                    and a failure's exact text (which may hold the recipient's address:
--                    only this table and the attempt's own row hold it).
--       dismissed_at when the quiz's taker dismissed the banner.
--
--   marking_alert_start
--       One row: the finish time of the last quiz finished before this migration ran.
--       Only a quiz finished after it can raise an alert, so nothing that was already
--       standing, or already over, when alerts went live sends an email or shows a banner.
--       It is read from the attempts themselves, in the app's own clock, not from the
--       database's: 0 when there was no finished quiz.
--
-- idx_marking_alerts_open holds only the rows not yet raised, a handful at most, so the
-- scheduled run's every-minute question "is there anything to do?" reads next to nothing.
--
-- Rollback: redeploy the previous Worker. It reads and writes neither table. The tables
-- and the index can stay in place, unused. Nothing has to be undone in D1.

CREATE TABLE marking_alerts (
  attempt_id    TEXT NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
  kind          TEXT NOT NULL CHECK (kind IN ('paused', 'could_not_be_marked')),
  noticed_at    INTEGER NOT NULL,
  seen_at       INTEGER NOT NULL,
  raised_at     INTEGER,
  claim         TEXT,
  mail          TEXT CHECK (mail IN ('accepted', 'failed', 'none')),
  mail_at       INTEGER,
  message_id    TEXT,
  failure       TEXT,
  dismissed_at  INTEGER,
  PRIMARY KEY (attempt_id, kind)
);

CREATE INDEX idx_marking_alerts_open ON marking_alerts(seen_at) WHERE raised_at IS NULL;

CREATE TABLE marking_alert_start (
  id              INTEGER PRIMARY KEY CHECK (id = 1),
  finished_after  INTEGER NOT NULL
);

INSERT INTO marking_alert_start (id, finished_after)
SELECT 1, COALESCE(MAX(finished_at), 0) FROM attempts;
