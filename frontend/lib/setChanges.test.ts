import assert from 'node:assert/strict';
import { test } from 'node:test';
import { changesOf, fingerprint, questionList, type EditedQuestion, type QuestionPayload } from './setChanges.ts';

const choice = (prompt: string): QuestionPayload => ({
  type: 'choice', prompt, explanation: null, points: 1,
  options: [{ body: 'yes', correct: true }, { body: 'no', correct: false }],
});

/** Ten questions as a page holds them just after reading the quiz: nothing changed yet. */
function page(versions: number[] = Array(10).fill(1)): EditedQuestion[] {
  return versions.map((version, i) => {
    const payload = choice(`Q${i + 1}`);
    return { origin: { position: i + 1, version, saved: fingerprint(payload) }, removed: false, payload };
  });
}

const SETTINGS = { title: 'A quiz', time_limit_minutes: 15, visibility: 'public', shuffle_options: true };

test('a page nothing was changed on has nothing to send', () => {
  assert.equal(changesOf(7, SETTINGS, { ...SETTINGS }, page()), null);
});

test('only the questions changed are sent, each with the version that was read', () => {
  const questions = page([1, 1, 4, 1, 1, 1, 1, 6, 1, 1]);
  questions[2].payload = choice('Q3, edited');
  questions[7].payload = { ...choice('Q8'), options: [{ body: 'yes', correct: false }, { body: 'no', correct: true }] };

  assert.deepEqual(changesOf(7, SETTINGS, { ...SETTINGS }, questions), {
    questions: [
      { position: 3, version: 4, question: questions[2].payload },
      { position: 8, version: 6, question: questions[7].payload },
    ],
  });
});

test('a save of questions alone does not send the revision, so it is not refused for it', () => {
  const questions = page();
  questions[2].payload = choice('Q3, edited');
  assert.ok(!('revision' in changesOf(7, SETTINGS, { ...SETTINGS }, questions)!));
});

test('a question edited and then put back as it was is not sent', () => {
  const questions = page();
  questions[2].payload = choice('Q3, edited');
  questions[2].payload = choice('Q3');
  assert.equal(changesOf(7, SETTINGS, { ...SETTINGS }, questions), null);
});

test('only the settings changed are sent, with the revision', () => {
  const changes = changesOf(7, SETTINGS, { ...SETTINGS, title: null, time_limit_minutes: 30 }, page());
  assert.deepEqual(changes, { revision: 7, settings: { title: null, time_limit_minutes: 30 } });
});

test('a removed question is sent by the position it was read at, with the revision', () => {
  const questions = page();
  questions[1].removed = true;
  questions[1].payload = choice('Q2, edited before it was removed');
  questions[8].removed = true;
  assert.deepEqual(changesOf(7, SETTINGS, { ...SETTINGS }, questions), { revision: 7, delete: [2, 9] });
});

test('an added question is sent whole, with the revision; one added and removed again is not', () => {
  const questions = page();
  questions.push({ origin: null, removed: false, payload: choice('New A') });
  questions.push({ origin: null, removed: true, payload: choice('Thought better of it') });
  questions.push({ origin: null, removed: false, payload: choice('New B') });
  assert.deepEqual(changesOf(7, SETTINGS, { ...SETTINGS }, questions), {
    revision: 7, add: [{ question: choice('New A') }, { question: choice('New B') }],
  });
});

test('everything changed at once is one save', () => {
  const questions = page();
  questions[0].removed = true;
  questions[3].payload = choice('Q4, edited');
  questions.push({ origin: null, removed: false, payload: choice('New') });
  assert.deepEqual(changesOf(7, SETTINGS, { ...SETTINGS, visibility: 'private' }, questions), {
    revision: 7,
    settings: { visibility: 'private' },
    questions: [{ position: 4, version: 1, question: choice('Q4, edited') }],
    delete: [1],
    add: [{ question: choice('New') }],
  });
});

test('questions are named as a sentence names them', () => {
  assert.equal(questionList([3]), 'question 3');
  assert.equal(questionList([8, 3]), 'questions 3 and 8');
  assert.equal(questionList([9, 3, 8]), 'questions 3, 8 and 9');
});
