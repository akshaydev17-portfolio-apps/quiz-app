import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ALERT_LABEL, alertHref, alertKey, alertsShown, alertText } from './alerts.ts';
import type { MarkingAlert } from './types.ts';

const alert = (over: Partial<MarkingAlert> = {}): MarkingAlert => ({
  attempt_id: 'a1b2', kind: 'paused', topic: 'RAG', quiz: 'Embeddings · Set 1', answers: 3, ...over,
});
const said = (a: MarkingAlert) => {
  const { before, quiz, after } = alertText(a);
  return before + quiz + after;
};

test('a paused quiz says how many answers are not marked yet and that they will be', () => {
  assert.equal(ALERT_LABEL.paused, 'Marking paused');
  assert.equal(
    said(alert()),
    '3 of your answers in Embeddings · Set 1 aren’t marked yet. ' +
      'Your answers are saved, and they’ll be marked automatically when marking resumes.',
  );
});

test('one answer reads in the singular', () => {
  assert.match(said(alert({ answers: 1 })), /^1 of your answers in Embeddings · Set 1 isn’t marked yet\. /);
});

test('an answer that couldn’t be marked says so and where to retry', () => {
  assert.equal(ALERT_LABEL.could_not_be_marked, 'Couldn’t be marked');
  for (const answers of [1, 2]) {
    assert.equal(
      said(alert({ kind: 'could_not_be_marked', answers })),
      `${answers} of your answers in Embeddings · Set 1 couldn’t be marked. ` +
        'Your answers are saved, and you can retry marking from your results where that’s possible.',
    );
  }
});

test('a banner says nothing an admin would: no reason, model, provider or time', () => {
  for (const kind of ['paused', 'could_not_be_marked'] as const) {
    assert.doesNotMatch(`${ALERT_LABEL[kind]} ${said(alert({ kind }))}`, /reason|model|provider|key|limit|minutes?|retry-after|\d{2}:\d{2}/i);
  }
});

test('the link opens that attempt’s results, with its id escaped', () => {
  assert.equal(alertHref(alert()), '/results?attempt=a1b2');
  assert.equal(alertHref({ attempt_id: 'a b&c' }), '/results?attempt=a%20b%26c');
});

test('a quiz with both kinds of problem has two banners', () => {
  assert.notEqual(alertKey(alert()), alertKey(alert({ kind: 'could_not_be_marked' })));
  assert.equal(alertKey(alert()), alertKey(alert({ answers: 9 })));
});

test('a quiz’s own results page leaves out the banners about that quiz and keeps the others', () => {
  const listed = [alert(), alert({ kind: 'could_not_be_marked' }), alert({ attempt_id: 'c3d4' })];
  assert.deepEqual(alertsShown(listed), listed);
  assert.deepEqual(alertsShown(listed, null), listed);
  assert.deepEqual(alertsShown(listed, 'a1b2'), [listed[2]]);
  assert.deepEqual(alertsShown(listed, 'c3d4'), listed.slice(0, 2));
  assert.deepEqual(alertsShown(listed, 'zz'), listed);
});
