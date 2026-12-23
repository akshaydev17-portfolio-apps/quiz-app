import assert from 'node:assert/strict';
import { test } from 'node:test';

import { scheduledReadFailedReport, scheduledReport, sentReport, istText } from './testAlert.ts';
import type { ScheduledTestAlert, TestAlertSent } from './types.ts';

const AT = 1_798_011_000_000; // 2026-12-23 07:30:00 UTC

const sent = (over: Partial<TestAlertSent> = {}): TestAlertSent => ({
  send_id: '4F9A2C7E', path: 'button', at: AT, to: 'admin@example.com', accepted: true,
  message_id: '<m@akshayprabhakant.com>', error: null, ...over,
});
const scheduled = (over: Partial<ScheduledTestAlert> = {}): ScheduledTestAlert => ({
  state: 'not_run', send_id: null, path: 'schedule', at: null, message_id: null, error: null, ...over,
});

test('a time is written exactly as the email writes it', () => {
  assert.equal(istText(AT), '2026-12-23 13:00:00 IST');
  assert.equal(istText(AT + 999), '2026-12-23 13:00:00 IST'); // the email has no fraction of a second
  assert.equal(istText(Date.UTC(2027, 0, 5, 20, 4, 9)), '2027-01-06 01:34:09 IST');
});

test('an accepted send says accepted by Cloudflare, never delivered', () => {
  const report = sentReport(sent());
  assert.equal(report.tone, 'ok');
  assert.equal(report.headline, 'Accepted by Cloudflare');
  assert.deepEqual(report.facts, [
    ['Send id', '4F9A2C7E'], ['How', 'You clicked Send test alert'], ['Time', '2026-12-23 13:00:00 IST'], ['To', 'admin@example.com'],
  ]);
  assert.match(report.note ?? '', /not proof of delivery/);
  assert.doesNotMatch(`${report.headline} ${report.note}`, /\bdelivered\b|\barrived\b/i);
});

test('a failed send shows the exact failure, with the same id, way it was sent, time and address', () => {
  const report = sentReport(sent({ accepted: false, message_id: null, error: 'E_SENDER_NOT_VERIFIED: email from x not allowed' }));
  assert.equal(report.tone, 'bad');
  assert.equal(report.headline, 'Not sent');
  assert.equal(report.detail, 'E_SENDER_NOT_VERIFIED: email from x not allowed');
  assert.equal(report.facts.length, 4);
});

test('the scheduled test, before it has run', () => {
  const report = scheduledReport(scheduled());
  assert.deepEqual([report.tone, report.headline, report.facts], ['quiet', 'Not run yet', []]);
});

test('the scheduled test, waiting on a misconfiguration, says why', () => {
  const report = scheduledReport(scheduled({ state: 'waiting', error: 'ADMIN_EMAILS holds 2 addresses' }));
  assert.deepEqual([report.tone, report.headline, report.detail], ['quiet', 'Waiting', 'ADMIN_EMAILS holds 2 addresses']);
});

test('the scheduled test, accepted, shows the id and time its email states', () => {
  const report = scheduledReport(scheduled({ state: 'accepted', send_id: 'B81D03A6', at: AT, message_id: '<m>' }));
  assert.equal(report.headline, 'Accepted by Cloudflare');
  assert.deepEqual(report.facts, [['Send id', 'B81D03A6'], ['How', 'Sent automatically by the scheduled job'], ['Time', '2026-12-23 13:00:00 IST']]);
  assert.match(report.note ?? '', /not proof of delivery/);
});

test('the scheduled test, failed, shows the exact failure and that it is not sent again', () => {
  const report = scheduledReport(scheduled({ state: 'failed', send_id: 'B81D03A6', at: AT, error: 'E_DAILY_LIMIT_EXCEEDED: daily limit' }));
  assert.deepEqual([report.tone, report.headline, report.detail, report.note],
    ['bad', 'Failed', 'E_DAILY_LIMIT_EXCEEDED: daily limit', 'It is not sent again.']);
});

test('the scheduled test, started with no outcome, is not called sent', () => {
  const report = scheduledReport(scheduled({ state: 'started', send_id: 'B81D03A6', at: AT }));
  assert.equal(report.tone, 'bad');
  assert.equal(report.headline, 'Started, with no outcome recorded');
  assert.match(report.note ?? '', /may or may not have gone out/);
});

test('the scheduled test, never read, shows the read error', () => {
  assert.deepEqual(scheduledReadFailedReport('HTTP 500', null),
    { tone: 'bad', headline: 'Could not be read', detail: 'HTTP 500', facts: [] });
});

test('the scheduled test, when a refresh fails, keeps its last known state and shows the read error', () => {
  const last = scheduled({ state: 'failed', send_id: 'B81D03A6', at: AT, error: 'E_DAILY_LIMIT_EXCEEDED: daily limit' });
  const { note, ...shown } = scheduledReadFailedReport('HTTP 500', last);
  const { note: knownNote, ...known } = scheduledReport(last);
  assert.deepEqual(shown, known);
  assert.ok(note?.startsWith(knownNote ?? ''));
  assert.match(note ?? '', /reading it again failed: HTTP 500/);
});
