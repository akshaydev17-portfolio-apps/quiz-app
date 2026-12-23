import assert from 'node:assert/strict';
import { afterEach, beforeEach, mock, test } from 'node:test';

import { ApiError } from './api.ts';
import {
  adminRetryNote, canRetry, FAST_MS, keepRefusals, markingNote, markingOf, MarkPoller, MAX_BACKOFF_MS, QUIET_AFTER_MS,
  refusalNote, refusalNotes, RETRY_FAILED, RETRY_LABEL, retryOffer, returnTime, SLOW_MS, startWarning, STATUS_BADGE,
  STATUS_NOTE, statusOf, takeRefusals, TOO_LONG_NOTE, triesLeft, usedUp, withMarking, type StopReason,
} from './marking.ts';
import type { AskAgain, Marking, MarkingStatus, Results, RetryRefusal, SubjectiveResult, WrittenMark } from './types.ts';

// -- fixtures ---------------------------------------------------------------------------------

type Answer = Marking['answers'][number];

/** Every try of the day still there, as the server says it of an answer that couldn't be marked. */
const ALL_LEFT: AskAgain = { left: 5, per_day: 5, back_at: null, too_long: false };

const marked = (id: number, awarded = 3): Answer =>
  ({ id, points: 4, awarded_points: awarded, evaluation: 'marked', marking_status: null, feedback: 'Clear.', ask_again: null });
const waiting = (id: number, status: MarkingStatus = 'being_marked'): Answer =>
  ({ id, points: 4, awarded_points: null, evaluation: 'awaiting', marking_status: status, feedback: null, ask_again: null });
const failed = (id: number, again: AskAgain = ALL_LEFT): Answer =>
  ({ id, points: 4, awarded_points: null, evaluation: 'unmarked', marking_status: 'could_not_be_marked', feedback: null,
     ask_again: again });

/** A reading: 10 marks of choice questions, out of 10 plus 4 per written answer. */
function reading(...answers: Answer[]): Marking {
  const awaiting = answers.filter((a) => a.evaluation === 'awaiting').length;
  const unmarked = answers.filter((a) => a.evaluation === 'unmarked').length;
  return {
    attempt: {
      id: 'a1', score: 10 + answers.reduce((sum, a) => sum + (a.awarded_points ?? 0), 0), max_score: 10 + 4 * answers.length,
      awaiting_count: awaiting, unmarked_count: unmarked, provisional: awaiting + unmarked > 0,
    },
    answers,
  };
}

/** Lets settled promises run their handlers. */
const drain = () => new Promise<void>((r) => setImmediate(r));

/**
 * A poller over a server the test scripts: `server.now` is what a read returns (or throws, when
 * it is an Error), `reads` counts the requests, `seen` is every reading handed to the page.
 */
function watch(initial: Marking) {
  const server: { now: Marking | Error } = { now: initial };
  const state = { reads: 0, hidden: false, seen: [] as Marking[], stops: [] as StopReason[] };
  const poller = new MarkPoller(initial, {
    read: async () => {
      state.reads += 1;
      if (server.now instanceof Error) throw server.now;
      return server.now;
    },
    onChange: (m) => state.seen.push(m),
    onStop: (why) => state.stops.push(why),
    hidden: () => state.hidden,
  });
  /** Let `ms` pass, a second at a time, so every due read is made and answered. */
  const pass = async (ms: number) => {
    for (let left = ms; left > 0; left -= 1_000) {
      mock.timers.tick(Math.min(1_000, left));
      await drain();
    }
  };
  const show = async (hidden: boolean) => {
    state.hidden = hidden;
    poller.visibilityChanged();
    await drain();
  };
  return { server, state, poller, pass, show };
}

beforeEach(() => mock.timers.enable({ apis: ['setTimeout', 'Date'], now: 1_800_000_000_000 }));
afterEach(() => mock.timers.reset());

// -- when it stops ----------------------------------------------------------------------------

test('with every answer marked it never asks', async () => {
  const { state, poller, pass } = watch(reading(marked(1), marked(2)));
  poller.start();
  assert.equal(poller.active, false);
  await pass(10 * 60_000);
  assert.equal(state.reads, 0);
  assert.deepEqual(state.stops, ['done']);
});

test('an answer that couldn’t be marked is nothing to wait for', async () => {
  const { state, poller, pass } = watch(reading(marked(1), failed(2)));
  poller.start();
  await pass(10 * 60_000);
  assert.equal(state.reads, 0);
  assert.deepEqual(state.stops, ['done']);
});

test('it asks every 5 seconds while an answer is being marked, and stops with the last mark', async () => {
  const { server, state, poller, pass } = watch(reading(waiting(1), waiting(2)));
  poller.start();
  assert.equal(poller.active, true);
  await pass(FAST_MS - 1_000);
  assert.equal(state.reads, 0);
  await pass(1_000);
  assert.equal(state.reads, 1);
  assert.deepEqual(state.seen, []); // the same reading again is not handed over

  server.now = reading(marked(1), waiting(2));
  await pass(FAST_MS);
  assert.equal(state.reads, 2);
  assert.deepEqual(state.seen, [server.now]);
  assert.deepEqual(state.stops, []);

  server.now = reading(marked(1), marked(2, 4));
  await pass(FAST_MS);
  assert.equal(state.reads, 3);
  assert.equal(state.seen.length, 2);
  assert.equal(state.seen[1].attempt.provisional, false);
  assert.deepEqual(state.stops, ['done']);
  assert.equal(poller.active, false);

  await pass(30 * 60_000); // and it asks nothing ever after
  assert.equal(state.reads, 3);
  assert.deepEqual(state.stops, ['done']);
});

test('it stops when the last waiting answer ends as couldn’t be marked', async () => {
  const { server, state, poller, pass } = watch(reading(waiting(1)));
  poller.start();
  server.now = reading(failed(1));
  await pass(FAST_MS);
  assert.deepEqual(state.seen, [server.now]);
  assert.deepEqual(state.stops, ['done']);
  await pass(10 * 60_000);
  assert.equal(state.reads, 1);
});

test('stop() ends it without a word, and a read still in flight is not handed over', async () => {
  const { server, state, poller, pass } = watch(reading(waiting(1)));
  poller.start();
  server.now = reading(marked(1));
  mock.timers.tick(FAST_MS); // the read has begun and is not answered yet
  assert.equal(state.reads, 1);
  poller.stop();
  await drain();
  await pass(10 * 60_000);
  assert.equal(state.reads, 1);
  assert.deepEqual(state.seen, []);
  assert.deepEqual(state.stops, []);
});

// -- the slow pace, and back to the fast one ---------------------------------------------------

for (const status of ['not_set_up', 'paused', 'limit_reached'] as const) {
  test(`while every waiting answer is ${status} it asks once a minute`, async () => {
    const { state, poller, pass } = watch(reading(waiting(1, status), waiting(2, status)));
    poller.start();
    assert.equal(poller.delay(), SLOW_MS);
    await pass(SLOW_MS - 1_000);
    assert.equal(state.reads, 0);
    await pass(1_000);
    assert.equal(state.reads, 1);
    await pass(10 * SLOW_MS);
    assert.equal(state.reads, 11);
    assert.equal(poller.active, true); // it waits as long as the answers do
  });
}

test('a page open a while in the slow pace picks up marks when marking resumes, and is fast again', async () => {
  const { server, state, poller, pass } = watch(reading(waiting(1, 'paused'), waiting(2, 'paused'), waiting(3, 'paused')));
  poller.start();
  await pass(30 * 60_000); // half an hour of a paused endpoint
  assert.equal(state.reads, 30);
  assert.deepEqual(state.seen, []);

  // Marking resumes: at the next slow read the page sees it, and from then on asks every 5 s.
  server.now = reading(marked(1), waiting(2), waiting(3));
  await pass(SLOW_MS);
  assert.equal(state.reads, 31);
  assert.deepEqual(state.seen, [server.now]);
  assert.equal(poller.delay(), FAST_MS);

  server.now = reading(marked(1), marked(2), waiting(3));
  await pass(FAST_MS);
  assert.equal(state.reads, 32);
  assert.equal(state.seen.length, 2);

  server.now = reading(marked(1), marked(2), marked(3));
  await pass(FAST_MS);
  assert.equal(state.reads, 33);
  assert.equal(state.seen.length, 3);
  assert.deepEqual(state.stops, ['done']);
});

test('a status that changes with no mark yet is handed over too, and sets the pace', async () => {
  const { server, state, poller, pass } = watch(reading(waiting(1, 'not_set_up')));
  poller.start();
  server.now = reading(waiting(1, 'being_marked')); // the owner added an entry
  await pass(SLOW_MS);
  assert.deepEqual(state.seen, [server.now]);
  assert.equal(poller.delay(), FAST_MS);
  server.now = reading(waiting(1, 'limit_reached'));
  await pass(FAST_MS);
  assert.equal(state.seen.length, 2);
  assert.equal(poller.delay(), SLOW_MS);
});

test('one paused answer beside others still being marked keeps the fast pace', async () => {
  const { server, state, poller, pass } = watch(reading(waiting(1), waiting(2), waiting(3)));
  poller.start();
  server.now = reading(waiting(1, 'paused'), waiting(2), waiting(3));
  await pass(FAST_MS);
  assert.equal(poller.delay(), FAST_MS);
  server.now = reading(waiting(1, 'paused'), marked(2), marked(3));
  await pass(FAST_MS);
  assert.deepEqual(state.seen.at(-1), server.now);
  assert.equal(poller.delay(), SLOW_MS);
});

test('being marked with no change for five minutes slows to once a minute, and a change is fast again', async () => {
  const { server, state, poller, pass } = watch(reading(waiting(1), waiting(2)));
  poller.start();
  await pass(QUIET_AFTER_MS);
  assert.equal(state.reads, QUIET_AFTER_MS / FAST_MS);
  assert.equal(poller.delay(), SLOW_MS);
  await pass(3 * SLOW_MS);
  assert.equal(state.reads, QUIET_AFTER_MS / FAST_MS + 3);

  server.now = reading(marked(1), waiting(2));
  await pass(SLOW_MS);
  assert.deepEqual(state.seen, [server.now]);
  assert.equal(poller.delay(), FAST_MS);
  const before = state.reads;
  await pass(4 * FAST_MS);
  assert.equal(state.reads, before + 4);
});

// -- a hidden tab -----------------------------------------------------------------------------

test('while the tab is hidden it asks nothing, however long', async () => {
  const { server, state, poller, pass, show } = watch(reading(waiting(1)));
  poller.start();
  await pass(FAST_MS);
  assert.equal(state.reads, 1);
  await show(true);
  server.now = reading(marked(1));
  await pass(60 * 60_000);
  assert.equal(state.reads, 1);
  assert.deepEqual(state.seen, []);
  assert.equal(poller.active, true);
});

test('back in view after its wait has passed, it asks at once', async () => {
  const { server, state, poller, pass, show } = watch(reading(waiting(1), waiting(2)));
  poller.start();
  await show(true);
  await pass(20 * 60_000);
  server.now = reading(marked(1), waiting(2));
  await show(false);
  mock.timers.tick(0);
  await drain();
  assert.equal(state.reads, 1);
  assert.deepEqual(state.seen, [server.now]);
  // Marks are arriving: the 5 s pace, though the page had been quiet for 20 minutes.
  assert.equal(poller.delay(), FAST_MS);
  server.now = reading(marked(1), marked(2));
  await pass(FAST_MS);
  assert.equal(state.reads, 2);
  assert.deepEqual(state.stops, ['done']);
});

test('back in view before its wait has passed, it waits the rest of it', async () => {
  const { state, poller, pass, show } = watch(reading(waiting(1)));
  poller.start();
  await pass(2_000);
  await show(true);
  await pass(1_000);
  await show(false); // 3 s after the page loaded
  mock.timers.tick(0);
  await drain();
  assert.equal(state.reads, 0);
  await pass(1_000);
  assert.equal(state.reads, 0);
  await pass(1_000);
  assert.equal(state.reads, 1);
});

test('a tab that goes hidden while a read is out does not ask twice on its return', async () => {
  const { state, poller, pass, show } = watch(reading(waiting(1)));
  poller.start();
  mock.timers.tick(FAST_MS); // the read has begun
  state.hidden = true;
  poller.visibilityChanged();
  state.hidden = false;
  poller.visibilityChanged();
  await drain();
  assert.equal(state.reads, 1);
  await pass(FAST_MS);
  assert.equal(state.reads, 2);
  await show(false);
  await pass(FAST_MS);
  assert.equal(state.reads, 3);
});

test('back from a hidden tab in the slow pace it picks up marks without a reload and is fast again', async () => {
  const { server, state, poller, pass, show } = watch(reading(waiting(1, 'limit_reached'), waiting(2, 'limit_reached')));
  poller.start();
  await pass(5 * SLOW_MS);
  assert.equal(state.reads, 5);
  await show(true);
  await pass(8 * 60 * 60_000); // overnight
  assert.equal(state.reads, 5);
  server.now = reading(marked(1), waiting(2)); // the limit has reset meanwhile
  await show(false);
  mock.timers.tick(0);
  await drain();
  assert.equal(state.reads, 6);
  assert.deepEqual(state.seen, [server.now]);
  assert.equal(poller.delay(), FAST_MS);
  server.now = reading(marked(1), marked(2));
  await pass(FAST_MS);
  assert.equal(state.reads, 7);
  assert.deepEqual(state.stops, ['done']);
});

// -- failed reads -----------------------------------------------------------------------------

test('after failed reads the wait doubles up to five minutes, and nothing is shown of them', async () => {
  const { server, state, poller } = watch(reading(waiting(1)));
  const start = Date.now();
  const at: number[] = [];
  server.now = new Error('offline');
  poller.start();
  // Step a second at a time and note when each read is made.
  let reads = 0;
  for (let s = 0; s < 30 * 60; s += 1) {
    mock.timers.tick(1_000);
    await drain();
    if (state.reads > reads) at.push((Date.now() - start) / 1_000);
    reads = state.reads;
  }
  const gaps = at.map((t, i) => t - (at[i - 1] ?? 0));
  assert.deepEqual(gaps.slice(0, 8), [5, 10, 20, 40, 80, 160, 300, 300]);
  assert.equal(Math.max(...gaps), MAX_BACKOFF_MS / 1_000);
  assert.deepEqual(state.seen, []);
  assert.deepEqual(state.stops, []);
  assert.equal(poller.active, true);
});

test('one read that works puts the wait back to normal', async () => {
  const { server, state, poller, pass } = watch(reading(waiting(1), waiting(2)));
  poller.start();
  server.now = new ApiError(503, 'unavailable');
  await pass(FAST_MS + 10_000 + 20_000); // three failures
  assert.equal(state.reads, 3);
  assert.equal(poller.delay(), 40_000);
  server.now = reading(marked(1), waiting(2));
  await pass(40_000);
  assert.equal(state.reads, 4);
  assert.equal(state.seen.length, 1);
  assert.equal(poller.delay(), FAST_MS);
  await pass(FAST_MS);
  assert.equal(state.reads, 5);
});

test('an ended sign-in stops it for good, and says so', async () => {
  const { server, state, poller, pass } = watch(reading(waiting(1)));
  poller.start();
  server.now = new ApiError(401, 'Sign-in required', true);
  await pass(FAST_MS);
  assert.deepEqual(state.stops, ['signed_out']);
  assert.equal(poller.active, false);
  await pass(60 * 60_000);
  assert.equal(state.reads, 1);
});

test('an attempt that is no longer there stops it', async () => {
  const { server, state, poller, pass } = watch(reading(waiting(1)));
  poller.start();
  server.now = new ApiError(404, 'attempt not found');
  await pass(FAST_MS);
  assert.deepEqual(state.stops, ['gone']);
  await pass(60 * 60_000);
  assert.equal(state.reads, 1);
});

// -- laying a reading over the page -------------------------------------------------------------

const written = (id: number, mark: Omit<Answer, 'id'>): SubjectiveResult => ({
  id, kind: 'subjective', prompt: `Q${id}`, is_correct: null, explanation: 'Because.', options: [],
  text_answer: `typed ${id}`, model_answer: `model ${id}`, ...mark,
});

function page(): Results {
  return {
    attempt: { id: 'a1', status: 'submitted', started_at: 1, finished_at: 2, score: 10, max_score: 18, awaiting_count: 2,
               unmarked_count: 0, provisional: true },
    set: { id: 2, name: 'Set', topic: 'Topic', scoring_policy: 'negative_marking', reveal_answers: true },
    questions: [
      { id: 5, kind: 'choice', prompt: 'C', points: 10, awarded_points: 10, is_correct: true, explanation: null, options: [] },
      written(6, waiting(6)),
      written(7, waiting(7, 'paused')),
    ],
  } as Results;
}

test('markingOf gives a results page’s written answers and score as the marking read does', () => {
  assert.deepEqual(markingOf(page()), {
    attempt: { id: 'a1', score: 10, max_score: 18, awaiting_count: 2, unmarked_count: 0, provisional: true },
    answers: [waiting(6), waiting(7, 'paused')],
  });
});

test('withMarking changes the score and the written answers’ marks, and nothing else', () => {
  const before = page();
  const now: Marking = {
    attempt: { id: 'a1', score: 13, max_score: 18, awaiting_count: 0, unmarked_count: 1, provisional: true },
    answers: [marked(6), failed(7), marked(99)], // 99 is not on this page
  };
  const after = withMarking(before, now);
  assert.deepEqual(after.attempt, { ...before.attempt, score: 13, awaiting_count: 0, unmarked_count: 1 });
  assert.equal(after.set, before.set);
  assert.equal(after.questions[0], before.questions[0]);
  assert.deepEqual(after.questions[1], { ...before.questions[1], ...marked(6) });
  assert.deepEqual(after.questions[2], { ...before.questions[2], ...failed(7) });
  assert.equal(after.questions.length, 3);
  assert.deepEqual(before, page()); // the page's own state is not written to
  assert.deepEqual(markingOf(after).answers, [marked(6), failed(7)]);
});

test('withMarking leaves an answer alone when the reading does not name it', () => {
  const before = page();
  const after = withMarking(before, { attempt: markingOf(before).attempt, answers: [marked(6)] });
  assert.equal(after.questions[2], before.questions[2]);
});

// -- the words ----------------------------------------------------------------------------------

const mark = (evaluation: WrittenMark['evaluation'], marking_status?: MarkingStatus | null) => ({ evaluation, marking_status });

test('statusOf names a status for exactly the answers without a mark', () => {
  assert.equal(statusOf(mark('awaiting', 'paused')), 'paused');
  assert.equal(statusOf(mark('awaiting', 'limit_reached')), 'limit_reached');
  assert.equal(statusOf(mark('unmarked', 'could_not_be_marked')), 'could_not_be_marked');
  for (const evaluation of ['marked', 'blank', 'flagged', null] as const) assert.equal(statusOf(mark(evaluation, null)), null);
});

test('statusOf reads an answer from a server that names no status by its evaluation alone', () => {
  assert.equal(statusOf(mark('awaiting')), 'being_marked');
  assert.equal(statusOf(mark('awaiting', null)), 'being_marked');
  assert.equal(statusOf(mark('unmarked')), 'could_not_be_marked');
});

test('each status has its own badge and sentence, in plain words', () => {
  assert.deepEqual(STATUS_BADGE, {
    being_marked: 'Being marked', not_set_up: 'AI marking not set up', paused: 'Marking paused',
    limit_reached: 'Marking limit reached', could_not_be_marked: 'Couldn’t be marked',
  });
  assert.equal(new Set(Object.values(STATUS_BADGE)).size, 5);
  assert.equal(new Set(Object.values(STATUS_NOTE)).size, 5);
  assert.equal(STATUS_NOTE.could_not_be_marked, 'The AI evaluator couldn’t mark this answer, so no marks have been added for it.');
  for (const status of ['not_set_up', 'paused', 'limit_reached'] as const) {
    assert.match(STATUS_NOTE[status], /Your answer is saved and will be marked/);
  }
});

test('no word a taker reads says the answer counts nothing, asks for a reload, or names a key, a provider or an amount', () => {
  const words = [
    ...Object.values(STATUS_BADGE), ...Object.values(STATUS_NOTE),
    ...(['not_set_up', 'paused', 'limit_reached'] as const).map(startWarning),
    ...markingNote([mark('awaiting', 'being_marked'), mark('awaiting', 'not_set_up'), mark('awaiting', 'paused'),
      mark('awaiting', 'limit_reached'), mark('unmarked', 'could_not_be_marked')]),
  ].join(' ');
  assert.doesNotMatch(words, /counts nothing|scored 0|reload|refresh|marked so far|only add marks/i);
  assert.doesNotMatch(words, /\bkey\b|provider|credit|claude|anthropic|\$|dollar|cap\b|429|quota|admin/i);
});

test('the note above the score says how many answers are in each status, shortly', () => {
  assert.deepEqual(markingNote([mark('marked', null), mark('blank', null)]), []);
  assert.deepEqual(markingNote([mark('awaiting', 'being_marked')]), ['1 written answer is being marked.']);
  assert.deepEqual(
    markingNote([mark('awaiting', 'paused'), mark('unmarked', 'could_not_be_marked'), mark('awaiting', 'being_marked'),
      mark('awaiting', 'being_marked'), mark('marked', null)]),
    ['2 written answers are being marked.', '1 written answer is waiting: AI marking is paused.',
      '1 written answer couldn’t be marked.'],
  );
  assert.deepEqual(markingNote([mark('awaiting', 'not_set_up'), mark('awaiting', 'not_set_up')]),
    ['2 written answers are waiting: AI marking isn’t set up yet.']);
  assert.deepEqual(markingNote([mark('awaiting', 'limit_reached')]),
    ['1 written answer is waiting: the limit on AI marking has been reached.']);
});

test('the start warning says which of the three it is, and that the quiz can still be taken', () => {
  assert.equal(startWarning('not_set_up'),
    'AI marking isn’t set up yet. You can still take this quiz: your written answers will be saved and marked later.');
  assert.match(startWarning('paused'), /^AI marking is paused at the moment\. You can still take this quiz/);
  assert.match(startWarning('limit_reached'), /^The limit on AI marking has been reached for now\. You can still take this quiz/);
});

// -- retry marking ------------------------------------------------------------------------------

/** Midnight UTC at the start of Thursday 24 December 2026: when a day's tries return. */
const THURSDAY_UTC = Date.UTC(2026, 11, 24);
/** As read aloud: the space before "am" is a narrow no-break one in some languages. */
const plain = (text: string) => text.replace(/\s/g, ' ');

test('an answer that couldn’t be marked offers the button with the tries left, by the server’s count', () => {
  assert.equal(RETRY_LABEL, 'Retry marking');
  assert.deepEqual(retryOffer(failed(1)), { button: true, left: '5 tries left today' });
  assert.deepEqual(retryOffer(failed(1, { ...ALL_LEFT, left: 1 })), { button: true, left: '1 try left today' });
  assert.equal(triesLeft(2), '2 tries left today');
});

test('with the tries used up there is no button: it says so, and when they return in the reader’s own time', () => {
  const none = { ...ALL_LEFT, left: 0, back_at: THURSDAY_UTC };
  const offer = retryOffer(failed(1, none), 'en-AU', 'Asia/Kolkata');
  assert.equal(offer?.button, false);
  assert.equal(plain(offer && !offer.button ? offer.text : ''),
    'All 5 tries for this answer are used for today. You can retry from Thu 5:30 am.');
  // The same moment, read in another place and language.
  assert.equal(plain(returnTime(THURSDAY_UTC, 'en-US', 'America/Los_Angeles')), 'Wed 4:00 PM');
  assert.equal(plain(returnTime(THURSDAY_UTC, 'en-GB', 'UTC')), 'Thu 00:00');
  assert.equal(usedUp({ per_day: 3, back_at: null }), 'All 3 tries for this answer are used for today.');
});

test('an answer too long to be marked has no button and says so, whatever its count', () => {
  for (const left of [0, 5]) {
    assert.deepEqual(retryOffer(failed(1, { ...ALL_LEFT, left, too_long: true })), { button: false, text: TOO_LONG_NOTE });
  }
  assert.equal(TOO_LONG_NOTE, 'This answer is too long to be marked.');
});

test('no other answer offers a retry, and neither does one whose server says nothing about it', () => {
  assert.equal(retryOffer(marked(1)), null);
  assert.equal(retryOffer(waiting(1)), null);
  assert.equal(retryOffer({ evaluation: 'blank', ask_again: null }), null);
  assert.equal(retryOffer({ evaluation: 'unmarked' }), null);          // a server from before retries
  assert.equal(retryOffer({ evaluation: 'unmarked', ask_again: null }), null);
  assert.equal(retryOffer({ evaluation: 'marked', ask_again: ALL_LEFT }), null);
});

test('a refused retry says why in plain words, and that no try was used', () => {
  assert.equal(refusalNote('not_set_up'), 'AI marking isn’t set up yet, so this answer can’t be retried now. No try was used.');
  assert.equal(refusalNote('paused'), 'AI marking is paused for now, so this answer can’t be retried now. No try was used.');
  assert.equal(refusalNote('limit_reached'),
    'The limit on AI marking has been reached for now, so this answer can’t be retried now. No try was used.');
  assert.equal(refusalNote('not_needed'), 'This answer no longer needs a retry. No try was used.');
  // These two the answer says by itself, in place of its button.
  assert.equal(refusalNote('none_left'), null);
  assert.equal(refusalNote('too_long'), null);
  assert.equal(refusalNote('something new' as RetryRefusal), null);
  assert.equal(RETRY_FAILED, 'The retry could not be sent. Check your connection and try again.');
  assert.deepEqual(refusalNotes({ 6: 'paused', 7: 'none_left', 8: 'not_needed' }),
    { 6: refusalNote('paused'), 8: refusalNote('not_needed') });
});

test('no word of a retry names a key, a provider, an amount or an admin', () => {
  const refusals: RetryRefusal[] = ['not_set_up', 'paused', 'limit_reached', 'none_left', 'not_needed', 'too_long'];
  const words = [
    RETRY_LABEL, TOO_LONG_NOTE, RETRY_FAILED, triesLeft(1), triesLeft(5),
    usedUp({ per_day: 5, back_at: THURSDAY_UTC }, 'en-AU', 'UTC'), ...refusals.map(refusalNote),
  ].join(' ');
  assert.doesNotMatch(words, /\bkey\b|provider|credit|claude|anthropic|\$|dollar|cap\b|429|quota|admin|reload|refresh/i);
});

test('History offers the retry only for a finished attempt the server says has an answer to retry now', () => {
  assert.equal(canRetry({ status: 'submitted', ask_again_count: 2 }), true);
  assert.equal(canRetry({ status: 'expired', ask_again_count: 1 }), true);
  assert.equal(canRetry({ status: 'submitted', ask_again_count: 0 }), false);
  assert.equal(canRetry({ status: 'submitted' }), false);              // a server from before retries
  assert.equal(canRetry({ status: 'in_progress', ask_again_count: 1 }), false);
});

/** The tab's storage, as far as the hand-over uses it. */
function storage(broken = false) {
  const kept = new Map<string, string>();
  const refuse = () => { throw new Error('storage is switched off'); };
  return {
    kept,
    getItem: broken ? refuse : (key: string) => kept.get(key) ?? null,
    setItem: broken ? refuse : (key: string, value: string) => void kept.set(key, value),
    removeItem: broken ? refuse : (key: string) => void kept.delete(key),
  };
}

test('what History’s retry was refused is handed to that attempt’s results page once', () => {
  const store = storage();
  keepRefusals(store, 'a1', { 6: 'paused', 7: 'not_needed' });
  assert.deepEqual(takeRefusals(store, 'a2'), {});                    // another attempt's page gets nothing
  assert.deepEqual(takeRefusals(store, 'a1'), { 6: 'paused', 7: 'not_needed' });
  assert.deepEqual(takeRefusals(store, 'a1'), {});                    // a reload does not say it again
  assert.equal(store.kept.size, 0);
  // Nothing refused: nothing kept, and what an earlier press left is dropped.
  keepRefusals(store, 'a1', { 6: 'paused' });
  keepRefusals(store, 'a1', {});
  assert.deepEqual(takeRefusals(store, 'a1'), {});
});

test('storage that is switched off or holds something else loses the sentences and nothing more', () => {
  const broken = storage(true);
  assert.doesNotThrow(() => keepRefusals(broken, 'a1', { 6: 'paused' }));
  assert.deepEqual(takeRefusals(broken, 'a1'), {});
  const store = storage();
  for (const junk of ['not json', '[1,2]', 'null', '"paused"', '{"6": 5}']) {
    store.kept.set('quiz.retry-refused.a1', junk);
    assert.deepEqual(takeRefusals(store, 'a1'), {});
  }
});

test('the reading a retry answers with is laid over the page: the answer is being marked, the tries are counted', () => {
  const before = withMarking(page(), reading(failed(6), failed(7)));
  assert.deepEqual(retryOffer(before.questions[1] as SubjectiveResult), { button: true, left: '5 tries left today' });
  const after = withMarking(before, reading(waiting(6), failed(7, { ...ALL_LEFT, left: 4 })));
  assert.equal(statusOf(after.questions[1] as SubjectiveResult), 'being_marked');
  assert.equal(retryOffer(after.questions[1] as SubjectiveResult), null);
  assert.deepEqual(retryOffer(after.questions[2] as SubjectiveResult), { button: true, left: '4 tries left today' });
  assert.deepEqual(markingOf(after).answers, [waiting(6), failed(7, { ...ALL_LEFT, left: 4 })]);
});

test('asking that had stopped for good goes on from the reading a retry answers with, to the mark', async () => {
  // The page's asking stopped: its one unmarked answer was nothing to wait for.
  const stopped = watch(reading(failed(1)));
  stopped.poller.start();
  assert.deepEqual(stopped.state.stops, ['done']);
  // The retry's answer is a new reading, and the page asks on from it (`ResultsView`).
  const { server, state, poller, pass } = watch(reading(waiting(1)));
  poller.start();
  assert.equal(poller.active, true);
  server.now = reading(marked(1, 3));
  await pass(FAST_MS);
  assert.deepEqual(state.seen, [reading(marked(1, 3))]);
  assert.deepEqual(state.stops, ['done']);
});

test('a change in the tries left alone is handed over while the page is asking', async () => {
  const { server, state, poller, pass } = watch(reading(waiting(1), failed(2)));
  poller.start();
  server.now = reading(waiting(1), failed(2, { ...ALL_LEFT, left: 4 }));   // retried and failed again, in another tab
  await pass(FAST_MS);
  assert.deepEqual(state.seen, [server.now]);
  server.now = reading(waiting(1), failed(2, { ...ALL_LEFT, left: 0, back_at: THURSDAY_UTC }));
  await pass(FAST_MS);
  assert.equal(state.seen.length, 2);
  poller.stop();
});

test('the admin’s retry says what it did, and what marking waits for when it cannot take the answer now', () => {
  assert.equal(adminRetryNote({ refused: null, waits_for: null }), 'Set to be marked again.');
  assert.equal(adminRetryNote({ refused: null, waits_for: 'paused' }),
    'Set to be marked again. Marking cannot take it now (Marking paused); it is marked when that clears.');
  assert.match(adminRetryNote({ refused: null, waits_for: 'limit_reached' }), /\(Marking limit reached\)/);
  assert.match(adminRetryNote({ refused: null, waits_for: 'not_set_up' }), /\(AI marking not set up\)/);
  assert.equal(adminRetryNote({ refused: 'not_needed', waits_for: null }),
    'Not retried: this answer is already marked, or is waiting to be.');
  assert.equal(adminRetryNote({ refused: 'too_long', waits_for: null }), 'Not retried: this answer is too long to send to a model.');
});
