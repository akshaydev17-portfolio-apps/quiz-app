// The test alert (docs/adr/0027): what the admin page says about a send, in words.
//
// Each send has a send id, a path and a time, and the email states all three in its
// subject and its body. The page shows the same three, written the same way, so an
// email in the inbox can be matched to the send that made it.

import type { ScheduledTestAlert, TestAlertPath, TestAlertSent } from './types';

/** `2026-12-23 07:30:00 UTC`: a send's time exactly as its email writes it (backend `mail.utc_text`). */
export function utcText(ms: number): string {
  return `${new Date(ms).toISOString().slice(0, 19).replace('T', ' ')} UTC`;
}

/** A path as the email names it. */
export const PATH_NAME: Record<TestAlertPath, string> = { button: 'Admin button', schedule: 'Scheduled job' };

/** One send, or the lack of one, as the page shows it. */
export type AlertReport = {
  /** `ok`: Cloudflare accepted the message. `bad`: it failed or was cut off. `quiet`: nothing was sent yet. */
  tone: 'ok' | 'bad' | 'quiet';
  headline: string;
  /** The exact failure, or why the scheduled test is waiting. */
  detail?: string;
  /** What the email states too, to match it by: label and value. */
  facts: [string, string][];
  note?: string;
};

/** Accepted is what Cloudflare said about the message, never that it arrived. */
const NOT_DELIVERY = 'Accepted means Cloudflare took the message. It is not proof of delivery: look for this send id in the inbox.';

function facts(sendId: string | null, path: TestAlertPath, at: number | null, to?: string | null): [string, string][] {
  const rows: [string, string][] = [];
  if (sendId) rows.push(['Send id', sendId]);
  rows.push(['Path', PATH_NAME[path]]);
  if (at !== null) rows.push(['Sent at', utcText(at)]);
  if (to) rows.push(['To', to]);
  return rows;
}

/** What one press of "Send test alert" came to. */
export function sentReport(sent: TestAlertSent): AlertReport {
  const rows = facts(sent.send_id, sent.path, sent.at, sent.to);
  return sent.accepted
    ? { tone: 'ok', headline: 'Accepted by Cloudflare', facts: rows, note: NOT_DELIVERY }
    : { tone: 'bad', headline: 'Not sent', detail: sent.error ?? 'no reason was given', facts: rows };
}

/** Where the one scheduled test alert stands. */
export function scheduledReport(s: ScheduledTestAlert): AlertReport {
  const rows = facts(s.send_id, 'schedule', s.at);
  switch (s.state) {
    case 'accepted':
      return { tone: 'ok', headline: 'Accepted by Cloudflare', facts: rows, note: NOT_DELIVERY };
    case 'failed':
      return { tone: 'bad', headline: 'Failed', detail: s.error ?? 'no reason was recorded', facts: rows,
               note: 'It is not sent again.' };
    case 'started':
      return { tone: 'bad', headline: 'Started, with no outcome recorded', facts: rows,
               note: 'The send began and its result was never written down, so it may or may not have gone out. It is not sent again.' };
    case 'waiting':
      return { tone: 'quiet', headline: 'Waiting', detail: s.error ?? undefined, facts: [],
               note: 'Nothing has been sent. It goes out once this is put right.' };
    default:
      return { tone: 'quiet', headline: 'Not run yet', facts: [],
               note: 'The scheduled job sends it by itself, once, within a few minutes of a deploy.' };
  }
}

/** The scheduled test when reading its state failed: the last known state, if any, with the read error. */
export function scheduledReadFailedReport(error: string, last: ScheduledTestAlert | null): AlertReport {
  if (!last) return { tone: 'bad', headline: 'Could not be read', detail: error, facts: [] };
  const known = scheduledReport(last);
  return { ...known, note: `${known.note} This is the last known state; reading it again failed: ${error}` };
}
