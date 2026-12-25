// Every page type, composed by the real site-shell (harness.mjs) and filled with
// realistic data, must lay out at exactly the phone's width: on Android a page
// wider than the viewport is zoomed out to fit, which shrinks all of its text.
// Each page is opened in headless Chrome with phone emulation (mobile, @3x) at
// 360, 390 and 412 px, in both site themes, and document.documentElement's
// scrollWidth and innerWidth must both equal the phone's width (a mobile
// browser widens innerWidth along with the layout when it zooms a too-wide
// page out, so innerWidth alone cannot catch it). A failure names the widest
// element that sticks out past the phone's width. A further test holds the results score to one
// line in its tile and the history to the phone's width, at 320 and 390 px; others hold History's
// score cell from 320 px to desktop, a result's option tag on a phone, "Retry marking" on the
// results page, in History and in the admin's list, a model answer that is one long unbroken
// string, the marking alerts' banners, and the evaluator's feedback, which opens and closes when
// it is long. The quiz API is answered from the fixtures below.
//
//   SITE_THEMES_DIR=/path/to/site-themes npm run test:overflow
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { chromium } from 'playwright-core';
import { APP, SHELL, session } from './harness.mjs';

const NOW = Date.UTC(2026, 10, 6, 9, 30);
const HOUR = 3_600_000;

const me = { email: 'akshay.prabhakant@example.com', display_name: 'Akshay', role: 'admin' };
const card = (id, name, short_name, extra = {}) => ({
  id, name, short_name, difficulty: 'medium', style: 'standard', time_limit_minutes: 20, question_count: 12,
  last: null, open_attempt: null, ...extra,
});
const topics = { topics: [
  { id: 1, name: 'Retrieval-augmented generation', groups: [
    { subtopic: null, sets: [card(1, 'RAG fundamentals · Set 1', 'RAG fundamentals · Set 1',
      { last: { attempt_id: 'a1', status: 'submitted', score: 9.5, max_score: 12 } })] },
    { subtopic: { id: 2, name: 'Embeddings and vector space' }, sets: [
      card(2, 'Embeddings and vector space · Set 1', 'Set 1', { open_attempt: { attempt_id: 'a2', remaining_ms: 7 * 60_000 } }),
      card(3, 'Embeddings and vector space · Set 2', 'Set 2', { difficulty: 'hard', style: 'scenario' }),
      card(5, 'Embeddings and vector space · Set 3', 'Set 3', { question_count: 1,
        last: { attempt_id: 'a4', status: 'submitted', score: 0, max_score: 0, provisional: false } }),
      // Its last attempt has written answers without a mark: the score reads "so far".
      card(6, 'Embeddings and vector space · Set 4', 'Set 4', {
        last: { attempt_id: 'a1', status: 'submitted', score: 7, max_score: 36, provisional: true } }),
    ] },
  ] },
  { id: 2, name: 'Distributed systems', groups: [
    { subtopic: { id: 3, name: 'Consensus and replication' }, sets: [card(4, 'Consensus and replication · Set 1', 'Set 1')] },
  ] },
] };
const setIntro = { id: 2, topic: 'Retrieval-augmented generation', subtopic: 'Embeddings and vector space',
  name: 'Embeddings and vector space · Set 1',
  description: 'Cosine similarity, normalisation, approximate nearest-neighbour indexes and their recall trade-offs.',
  time_limit_minutes: 20, question_count: 12, subjective_count: 2, max_attempts: 3, attempts_used: 1, open_attempt_id: null,
  // AI marking is not available right now: the start page says so (the longest of its three notices).
  marking_unavailable: 'limit_reached' };
const questions = [
  { id: 11, kind: 'choice', prompt: 'Which of these make **cosine similarity** equal to the dot product?\n\n```python\nimport numpy as np\nq = np.asarray(query_embedding, dtype=np.float32) / np.linalg.norm(query_embedding)\n```',
    options: [{ id: 111, body: 'Both vectors are L2-normalised' }, { id: 112, body: 'The vectors have the same dimension' },
      { id: 113, body: 'The index is built as\n\n```python\nindex = faiss.IndexFlatIP(dim); index.add(np.stack([v / np.linalg.norm(v) for v in vectors]))\n```' },
      { id: 114, body: 'Neither vector has a negative component (see https://github.com/facebookresearch/faiss/wiki/MetricType-and-distances#metric_inner_product)' }] },
  { id: 12, kind: 'choice', prompt: 'An HNSW index returns fewer true neighbours after you lower `efSearch`. Why?',
    options: [{ id: 121, body: 'The search keeps a shorter candidate list per layer' }, { id: 122, body: 'The graph is rebuilt with fewer links' }] },
];
// A subjective question: typed into a text box, marked 0–4 by the AI evaluator against its model answer.
// The typed answer and the model answer carry a long unbroken URL and a fenced block.
const LONG_TYPED = 'Each model learns its own space, see https://github.com/facebookresearch/faiss/wiki/MetricType-and-distances#metric_inner_product_and_cosine_similarity_explained\n\nSo re-embed.';
const written = { id: 13, kind: 'subjective', prompt: 'In two or three sentences: why does swapping the embedding model force a full re-index, even at the same dimension?', options: [],
  max_text_length: 2_000 };
const MODEL_ANSWER = 'Each model learns its own vector space, so old and new vectors are not comparable:\n\n```python\nindex.reset(); index.add(np.stack([new_model.encode(chunk) for chunk in all_chunks_in_the_corpus_without_exception]))\n```';
const sessionOf = (id, qs, extra = {}) => ({
  attempt: { id, set_id: 2, status: 'in_progress', started_at: NOW - 13 * 60_000, deadline_at: NOW + 7 * 60_000, paused_at: null },
  server_now: NOW, set: { name: setIntro.name, topic: setIntro.topic, subtopic: setIntro.subtopic },
  questions: qs.map((q) => ({ max_text_length: null, ...q })), selections: {}, texts: {}, ...extra,
});
const attemptSession = sessionOf('a2', [...questions, written], { selections: { 11: [111] } });
/** The same paper opened on its subjective question, with a long typed answer in the box. */
const writtenSession = sessionOf('a3', [written, ...questions], { texts: { 13: LONG_TYPED } });
// The evaluator's feedback is plain text and can carry a long unbroken token too.
const FEEDBACK = 'You explain that each model has its own vector space; you do not say why the same dimension is no help (see https://example.com/a-very-long-unbroken-reference-to-vector-space-compatibility).';
const writtenResult = (id, prompt, extra) => ({ id, kind: 'subjective', prompt, points: 4, awarded_points: null, is_correct: null,
  explanation: 'Same dimension is a storage coincidence, not compatibility.', options: [], evaluation: 'awaiting',
  marking_status: null, feedback: null, text_answer: LONG_TYPED, model_answer: MODEL_ANSWER, ...extra });
// Negative marking, below zero: the first question is +2 −1, the second left blank at −2; then a written
// answer in each state: AI-marked with feedback, one in each of the four waiting statuses (so the score is
// "so far"), one the evaluator couldn't mark (no 0 scored), and one flagged with 0 before that state existed.
const WAITING = [
  [14, 'In one sentence: what does normalising embeddings to unit length buy you?', 'being_marked'],
  [17, 'Why does cosine similarity ignore vector length?', 'not_set_up'],
  [18, 'What does a re-ranker add after retrieval?', 'paused'],
  [19, 'Why is recall@k measured against exact search?', 'limit_reached'],
];
const results = {
  attempt: { id: 'a1', status: 'submitted', started_at: NOW - 2 * HOUR, finished_at: NOW - HOUR, score: 2, max_score: 32,
             awaiting_count: 4, unmarked_count: 1, provisional: true },
  set: { id: 2, name: setIntro.name, topic: setIntro.topic, scoring_policy: 'negative_marking', reveal_answers: true },
  questions: questions.map((q, i) => ({ id: q.id, kind: 'choice', prompt: q.prompt, points: 2, awarded_points: i ? -2 : 1, is_correct: false,
    explanation: 'Normalising both vectors makes the denominator 1, so cosine similarity reduces to the inner product.',
    options: q.options.map((o, j) => ({ id: o.id, body: o.body, selected: !i && (j === 0 || j === 2), correct: j === 0 })) })).concat([
    writtenResult(written.id, written.prompt, { evaluation: 'marked', awarded_points: 3, feedback: FEEDBACK }),
    ...WAITING.map(([id, prompt, marking_status]) => writtenResult(id, prompt, { marking_status })),
    writtenResult(15, 'Why can an approximate index miss a true nearest neighbour?', { evaluation: 'flagged', awarded_points: 0 }),
    writtenResult(16, 'Why does a larger chunk overlap cost index size?', { evaluation: 'unmarked', marking_status: 'could_not_be_marked',
      ask_again: { left: 5, per_day: 5, back_at: null, too_long: false } }),
  ]),
};
/** What the open results page asks again (GET /attempts/{id}/marking): the score and each written answer's mark. */
const markingOf = (r) => ({
  attempt: { id: r.attempt.id, score: r.attempt.score, max_score: r.attempt.max_score, awaiting_count: r.attempt.awaiting_count,
             unmarked_count: r.attempt.unmarked_count, provisional: r.attempt.provisional },
  answers: r.questions.filter((q) => q.kind === 'subjective').map((q) => ({ id: q.id, points: q.points,
    awarded_points: q.awarded_points, evaluation: q.evaluation, marking_status: q.marking_status ?? null, feedback: q.feedback,
    ask_again: q.ask_again ?? null })),
});
// Answers that couldn't be marked, in each state a retry can be in: tries left, the day's tries used
// up (they return at the next UTC midnight), and too long to be marked at all.
const couldNot = (id, prompt, ask_again) => writtenResult(id, prompt, { evaluation: 'unmarked', marking_status: 'could_not_be_marked', ask_again });
const TRIES = { left: 5, per_day: 5, back_at: null, too_long: false };
const retryResults = {
  attempt: { id: 'a5', status: 'submitted', started_at: NOW - 5 * HOUR, finished_at: NOW - 4 * HOUR, score: 1, max_score: 16,
             awaiting_count: 0, unmarked_count: 3, provisional: true },
  set: results.set,
  questions: [results.questions[0],
    couldNot(21, WAITING[0][1], { ...TRIES, left: 1 }),
    couldNot(22, WAITING[1][1], { ...TRIES, left: 0, back_at: Date.UTC(2026, 10, 7) }),
    couldNot(23, WAITING[2][1], { ...TRIES, left: 0, too_long: true })],
};
// An all-written set taken before written answers were marked: nothing in it is marked, so 0 out of 0.
const unmarkedResults = {
  attempt: { id: 'a4', status: 'submitted', started_at: NOW - 3 * HOUR, finished_at: NOW - 3 * HOUR + 10 * 60_000, score: 0, max_score: 0,
             awaiting_count: 0, unmarked_count: 0, provisional: false },
  set: { id: 5, name: 'Embeddings and vector space · Set 3', topic: setIntro.topic, scoring_policy: 'negative_marking', reveal_answers: true },
  questions: [writtenResult(written.id, written.prompt, { points: null, evaluation: null })],
};
const history = { attempts: [
  { id: 'a2', set_id: 2, name: 'Embeddings and vector space · Set 1', topic: 'Retrieval-augmented generation', status: 'in_progress',
    started_at: NOW - 13 * 60_000, finished_at: null, score: null, max_score: null, awaiting_count: 0, unmarked_count: 0,
    provisional: false },
  { id: 'a1', set_id: 2, name: 'Embeddings and vector space · Set 1', topic: 'Retrieval-augmented generation', status: 'submitted',
    started_at: NOW - 2 * HOUR, finished_at: NOW - HOUR, score: 9.5, max_score: 12, awaiting_count: 0, unmarked_count: 0,
    provisional: false },
  { id: 'a4', set_id: 5, name: unmarkedResults.set.name, topic: unmarkedResults.set.topic, status: 'submitted',
    started_at: unmarkedResults.attempt.started_at, finished_at: unmarkedResults.attempt.finished_at, score: 0, max_score: 0,
    awaiting_count: 0, unmarked_count: 0, provisional: false },
  { id: 'a0', set_id: 4, name: 'Consensus and replication · Set 1', topic: 'Distributed systems', status: 'expired',
    started_at: NOW - 30 * HOUR, finished_at: NOW - 29 * HOUR, score: -13.5, max_score: 24, awaiting_count: 2,
    unmarked_count: 1, provisional: true, ask_again_count: 1 },      // its unmarked answer can be retried now
] };
const adminSets = { sets: [
  { id: 2, topic: 'Retrieval-augmented generation', name: 'Embeddings and vector space · Set 1', status: 'published', visibility: 'private', question_count: 12, attempt_count: 14 },
  { id: 3, topic: 'Retrieval-augmented generation', name: 'Embeddings and vector space · Set 2', status: 'draft', visibility: 'public', question_count: 10, attempt_count: 0 },
  { id: 4, topic: 'Distributed systems', name: 'Consensus and replication · Set 1', status: 'archived', visibility: 'public', question_count: 8, attempt_count: 3 },
] };
const adminSet = {
  id: 2, revision: 4, name: setIntro.name, topic: setIntro.topic, subtopic: setIntro.subtopic, status: 'published', seq: 1, question_count: 2,
  difficulty: 'medium', style: 'standard', title: null, description: setIntro.description, time_limit_minutes: 20,
  scoring_policy: 'partial', max_attempts: 3, shuffle_questions: true, shuffle_options: true, reveal_answers: true,
  visibility: 'public', question_versions: [1, 3, 1],
  questions: questions.map((q) => ({ type: 'choice', prompt: q.prompt, explanation: null, points: 1,
    options: q.options.map((o, j) => ({ body: o.body, correct: j === 0 })) })).concat([
    { type: 'subjective', prompt: written.prompt, explanation: null, model_answer: MODEL_ANSWER,
      key_points: ['Each embedding model learns its own vector space', 'Old and new vectors cannot be compared, whatever their dimension'] },
  ]),
};
// The admin's evaluators: keys in each state (one out of credit, one with a cloud budget), long
// labels, ids and endpoints, entries with and without a cap, and the published presets.
const SOURCE = 'Anthropic list price, platform.claude.com/docs/en/about-claude/pricing, read 2026-11-13 (Claude Haiku 5.5: prompts up to 100k tokens).';
const field = (name, label, secret, placeholder = '', help = '') => ({ name, label, secret, placeholder, help });
const budgetReading = { limit: 50, spent: 12.5, remaining: 37.5, currency: 'USD',
  source: 'AWS Budgets "quiz-app-evaluator-monthly-budget" (monthly)', as_of: 1794580000000 };
const evaluatorKey = (id, provider, provider_label, label, extra = {}) => ({ id, provider, provider_label, label, hint: '…a1b2',
  settings: {}, billing: null, state: 'ready', problem: null, unusable_since: null, retry_at: null, checked_at: null,
  check_result: null, reads_balance: false, provider_budget: null, provider_budget_error: null, spent_usd: 0.0123,
  entries: 1, created_at: 1794570000000, ...extra });
const evaluatorEntry = (id, key, model, extra = {}) => ({ id, key_id: key.id, key_label: key.label, provider: key.provider,
  provider_label: key.provider_label, model, position: id - 1, usable: true, problem: null, monthly_cap_usd: 5,
  spent_usd: 0.0123, left_of_cap_usd: 4.9877, provider_budget: null, input_price_per_mtok: 0.1, output_price_per_mtok: 0.5,
  paused_until: null, pause_reason: null, ...extra });
const personal = evaluatorKey(1, 'anthropic', 'Anthropic API', 'Anthropic, personal default workspace', {
  state: 'out_of_credit', problem: 'out of credit at provider', unusable_since: 1794580000000, retry_at: 1794583600000,
  checked_at: 1794580000000, check_result: 'out of credit at provider' });
const work = evaluatorKey(2, 'bedrock', 'Amazon Bedrock', 'Work AWS account', {
  settings: { region: 'ap-southeast-2' }, billing: { settings: { account_id: '123456789012', budget_name: 'quiz-app-evaluator-monthly-budget' } },
  reads_balance: true, provider_budget: budgetReading });
const foundry = evaluatorKey(3, 'azure', 'Azure AI Foundry', 'Foundry', {
  settings: { endpoint: 'https://my-very-long-resource-name-for-the-quiz-app.services.ai.azure.com/anthropic' },
  provider_budget_error: 'Microsoft Entra refused the billing credential (401 invalid_client)', entries: 1 });
const adminEvaluators = {
  month: '2026-11',
  key_storage: { ready: true, secret: 'KEY_ENCRYPTION_KEY' },
  providers: [
    { id: 'anthropic', label: 'Anthropic API', key_fields: [field('api_key', 'API key', true, 'paste the key')], billing: null,
      balance_note: "Anthropic has no API for an account's prepaid balance. The page shows this month's spend from each call's tokens, and marks the key out of credit when Anthropic refuses a call for credit." },
    { id: 'bedrock', label: 'Amazon Bedrock',
      key_fields: [field('api_key', 'Bedrock API key', true, 'paste the key'), field('region', 'Region', false, 'us-east-1')],
      billing: { label: 'AWS Budgets, read-only', fields: [
        field('aws_access_key_id', 'Access key ID', true, 'AKIA…', 'An IAM user or role key allowed only budgets:ViewBudget.'),
        field('aws_secret_access_key', 'Secret access key', true, 'paste the secret'),
        field('account_id', 'AWS account ID', false, '123456789012'), field('budget_name', 'Budget name', false, 'quiz-ai')] },
      balance_note: 'With a read-only AWS Budgets credential, the page shows the budget’s own figures.' },
    { id: 'azure', label: 'Azure AI Foundry',
      key_fields: [field('api_key', 'API key', true, 'paste the key'),
        field('endpoint', 'Endpoint', false, 'https://<resource>.services.ai.azure.com/anthropic')],
      billing: { label: 'Azure Cost Management, read-only', fields: [field('tenant_id', 'Tenant ID', false), field('client_id', 'Client ID', false),
        field('client_secret', 'Client secret', true), field('scope', 'Scope', false), field('budget_name', 'Budget name', false)] },
      balance_note: 'With a read-only Azure budget credential, the page shows the budget’s own figures.' },
  ],
  keys: [personal, work, foundry],
  entries: [
    evaluatorEntry(1, personal, 'claude-haiku-5-5', { usable: false, problem: 'out of credit at provider' }),
    evaluatorEntry(2, work, 'anthropic.claude-sonnet-5-5', { monthly_cap_usd: null, left_of_cap_usd: null, spent_usd: 0,
      provider_budget: budgetReading, input_price_per_mtok: 2, output_price_per_mtok: 10 }),
    evaluatorEntry(3, foundry, 'my-claude-haiku-deployment-for-the-quiz-app-evaluation', { monthly_cap_usd: 12.5, left_of_cap_usd: 12.5,
      paused_until: 1794583600000, pause_reason: 'provider rate limit, marking paused' }),
  ],
  defaults: { monthly_cap_usd: 5 },
  price_presets: [{ provider: 'anthropic', model: 'claude-haiku-5-5', input_price_per_mtok: 0.1, output_price_per_mtok: 0.5, source: SOURCE }],
  queue: { awaiting: 3, flagged: 1, awaiting_reasons: { 'out of credit at provider': 2, 'daily limit per person reached': 1 },
           unmarked: 2, unmarked_reasons: { 'invalid reply': 1, 'provider error': 1 },
           // Each answer that couldn't be marked, anyone's: long names, addresses and prompts included.
           unmarked_answers: [
             { attempt_id: 'a5', question_id: 21, taker: 'a.reader.with.a.very.long.address@students.example.com',
               taker_name: 'Aarav Krishnamurthy-Venkataraman', quiz: 'Chunking strategies for long technical documents · Set 12',
               question_number: 7, prompt: WAITING[0][1], since: NOW - 4 * HOUR, reason: 'invalid reply', calls: 3 },
             { attempt_id: 'a0', question_id: 31, taker: 'b@example.com', taker_name: null, quiz: 'Consensus and replication · Set 1',
               question_number: 2, prompt: WAITING[3][1], since: NOW - 29 * HOUR, reason: 'provider error', calls: 6 },
             // Too long to send to a model: no retry can change that, so the list offers none.
             { attempt_id: 'a5', question_id: 23, taker: 'c@example.com', taker_name: null, quiz: 'Consensus and replication · Set 1',
               question_number: 3, prompt: WAITING[2][1], since: NOW - 30 * HOUR, reason: 'too long to evaluate', calls: 0,
               too_long: true },
           ] },
  quotas: { per_user_daily: 20, global_daily: 300, calls_today: 17 },
};

// What a signed-out visitor reads: the cards without anyone's attempts, and one set for View.
const publicCard = ({ last, open_attempt, ...rest }) => rest;
const publicTopics = { topics: topics.topics.map((t) => ({ ...t, groups: t.groups.map((g) => ({ ...g, sets: g.sets.map(publicCard) })) })) };
const publicSet = {
  set: { id: 2, name: setIntro.name, topic: setIntro.topic, subtopic: setIntro.subtopic, description: setIntro.description,
    time_limit_minutes: 20, question_count: 2, reveal_answers: true },
  questions: questions.map((q) => ({ id: q.id, kind: 'choice', prompt: q.prompt,
    explanation: 'Normalising both vectors makes the denominator 1, so cosine similarity reduces to the inner product.',
    model_answer: null,
    options: q.options.map((o, j) => ({ id: o.id, body: o.body, correct: j === 0 })) })).concat([
    { id: written.id, kind: 'subjective', prompt: written.prompt, explanation: null, model_answer: MODEL_ANSWER, options: [] },
  ]),
};

// A model answer that is one unbroken string, as a pasted token or a line without spaces is.
const UNBROKEN = 'retrieval'.repeat(400);
const unbrokenResults = {
  attempt: { ...unmarkedResults.attempt, id: 'a6', score: 3, max_score: 4 },
  set: results.set,
  questions: [writtenResult(written.id, written.prompt, { evaluation: 'marked', awarded_points: 3, feedback: FEEDBACK,
    text_answer: 'Each model has its own space.', model_answer: UNBROKEN })],
};
// The evaluator's feedback at three lengths, each on its own answer: longer than any screen shows
// in a few lines; long on a phone only; and short. A real reply does run past the 300 characters
// the prompt asks for, and the whole of it is stored and sent.
const LONG_FEEDBACK = 'You are right that a new model changes the vectors, and you say so in your own words. '
  + 'You do not explain that each model learns its own vector space, which is the reason the question asks for. '
  + 'You also leave out that old and new vectors cannot be compared, so a query embedded by the new model would be '
  + 'matched against stored vectors that mean something else, whatever their dimension. '
  + 'Saying that the index is simply out of date is not the same point: nothing is stale, the numbers are in a '
  + 'different space, and no amount of refreshing the old vectors would bring them into the new one. '
  + 'The remark about cost is true but beside the question, and the claim that the two models must share a '
  + 'tokenizer is wrong, which costs a level by itself. '
  + 'To earn full marks, state both points and tie them to why every stored vector has to be embedded again.';
const MIDDLE_FEEDBACK = 'You name the cause, that each model learns its own vector space, and you say it plainly. '
  + 'You stop short of the consequence: old and new vectors cannot be compared, so a query from the new model '
  + 'would be matched against stored vectors that mean something else. '
  + 'Say that as well and the answer is complete, at any dimension the two models happen to share.';
const SHORT_FEEDBACK = 'Complete and precise: both points, in your own words.';
const feedbackResults = {
  attempt: { ...unmarkedResults.attempt, id: 'a7', score: 9, max_score: 12 },
  set: results.set,
  questions: [[31, LONG_FEEDBACK, 2], [32, MIDDLE_FEEDBACK, 3], [33, SHORT_FEEDBACK, 4]].map(([id, feedback, awarded_points]) =>
    writtenResult(id, written.prompt, { evaluation: 'marked', awarded_points, feedback, text_answer: 'A new model changes the vectors.' })),
};
// The banners a signed-in reader is shown (GET /alerts): one of each kind, the first with a long quiz name.
const alerts = { alerts: [
  { attempt_id: 'a1', kind: 'paused',
    quiz: 'Chunking strategies for long technical documents with tables and code · Set 12', answers: 3 },
  { attempt_id: 'a5', kind: 'could_not_be_marked',
    quiz: 'Embeddings and vector space · Set 1', answers: 1 },
] };

/** GET /quiz/api<path> → body. */
const API = {
  '/alerts': alerts, '/attempts/a6/results': unbrokenResults, '/attempts/a6/marking': markingOf(unbrokenResults),
  '/attempts/a7/results': feedbackResults, '/attempts/a7/marking': markingOf(feedbackResults),
  '/me': me, '/topics': topics, '/sets/2': setIntro, '/attempts/a2': attemptSession, '/attempts/a3': writtenSession, '/attempts/a1/results': results,
  '/attempts/a1/marking': markingOf(results),
  '/attempts/a4/results': unmarkedResults, '/attempts/a4/marking': markingOf(unmarkedResults),
  '/attempts/a5/results': retryResults, '/attempts/a5/marking': markingOf(retryResults),
  '/attempts': history, '/admin/sets': adminSets, '/admin/sets/2': adminSet, '/admin/evaluators': adminEvaluators,
  '/public/topics': publicTopics, '/public/sets/2': publicSet,
};

/** Each page type, the element whose presence means its data has rendered, and whether the reader is signed out. */
const PAGES = {
  '/quiz': { ready: '.shead' },
  '/quiz/set?id=2': { ready: 'h1, h2' },
  '/quiz/play?attempt=a2': { ready: '.opt' },
  '/quiz/play?attempt=a3': { ready: 'textarea.written' },
  '/quiz/results?attempt=a1': { ready: '.answer-block.model' },
  '/quiz/results?attempt=a4': { ready: '.answer-block.model' },
  '/quiz/results?attempt=a5': { ready: '.retry .btn' },
  '/quiz/results?attempt=a6': { ready: '.answer-block.model' },
  // Long feedback: "Show more" is there before the page is measured, and expandAll opens it.
  '/quiz/results?attempt=a7': { ready: '.answer-block.feedback .more' },
  '/quiz/history': { ready: '.table td' },
  '/quiz/admin': { ready: '.table td' },
  '/quiz/admin/edit?id=2': { ready: 'textarea' },
  '/quiz/admin/evaluators': { ready: '.ev-entry' },
  // Signed out: Access redirects every protected API call to its sign-in.
  '/quiz?signed-out': { ready: '.shead', signedOut: true },
  '/quiz/view?id=2': { ready: '.answer-block.model', signedOut: true },
};
/** The public reads; every other API path is protected. */
const isPublic = (path) => path.startsWith('/public/');
const WIDTHS = [360, 390, 412];
const THEMES = ['classic-light', 'classic-dark'];

let browser;
before(async () => {
  browser = await chromium.launch({ channel: 'chrome' });
});
after(() => browser?.close());

/** Answers the quiz API from the fixtures above; a protected call redirects to sign-in while `signedOut()` holds. */
function answerApi(context, signedOut = () => false) {
  return context.route((url) => url.pathname.startsWith('/quiz/api/'), (route) => {
    const path = new URL(route.request().url()).pathname.slice('/quiz/api'.length);
    if (signedOut() && !isPublic(path)) {
      return route.fulfill({ status: 302, headers: { location: 'https://team.cloudflareaccess.com/cdn-cgi/access/login' } });
    }
    const body = API[path];
    return body ? route.fulfill({ json: body }) : route.fulfill({ status: 404, json: { error: 'not found' } });
  });
}

/** Opens every collapsed section (the home page's topics and subtopics), so all of its content is laid out. */
async function expandAll(page) {
  for (let i = 0; i < 20; i++) {
    const closed = page.locator('button[aria-expanded="false"]:visible');
    if ((await closed.count()) === 0) return;
    await closed.first().click();
  }
}

/** scrollWidth and innerWidth, and the widest element reaching past `vw`, the phone's width. */
function measure(page, vw) {
  return page.evaluate((vw) => {
    // Content inside a scroll container (a code block, a scrolling table) moves the page no wider.
    const scrolledAway = (el) => {
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        if (getComputedStyle(p).overflowX !== 'visible') return true;
      }
      return false;
    };
    let widest = null;
    for (const el of document.querySelectorAll('body *')) {
      if (scrolledAway(el)) continue;
      const right = el.getBoundingClientRect().right;
      if (right > vw + 0.5 && (!widest || right > widest.right)) {
        widest = { right: Math.round(right), el: `${el.tagName.toLowerCase()}${el.className && typeof el.className === 'string' ? `.${el.className.trim().split(/\s+/).join('.')}` : ''}` };
      }
    }
    return { scrollWidth: document.documentElement.scrollWidth, innerWidth, widest };
  }, vw);
}

test('every page type lays out at exactly the phone width (360, 390, 412 px; both themes)', async (t) => {
  const s = await session(t, [APP, SHELL]);
  const failures = [];
  for (const theme of THEMES) {
    for (const width of WIDTHS) {
      const context = await browser.newContext({ viewport: { width, height: 844 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true });
      await context.addInitScript((id) => { try { localStorage.setItem('site-theme', id); } catch {} }, theme);
      let signedOut = false;
      await answerApi(context, () => signedOut);
      for (const [path, { ready, signedOut: out = false }] of Object.entries(PAGES)) {
        signedOut = out;
        const page = await context.newPage();
        await page.goto(`${s.base}${path}`, { waitUntil: 'load' }).catch((err) => {
          throw new Error(`${err.message}\nwrangler dev:\n${s.log().slice(-3000)}`);
        });
        await page.waitForSelector(ready, { state: 'attached' });
        await expandAll(page);
        assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), theme);
        const m = await measure(page, width);
        if (m.scrollWidth !== width || m.innerWidth !== width) failures.push(`${theme} @${width}: ${path} lays out at ${m.scrollWidth} px, innerWidth ${m.innerWidth} (widest: ${JSON.stringify(m.widest)})`);
        await page.close();
      }
      await context.close();
    }
  }
  assert.deepEqual(failures, []);
});

test('on a phone the score is one line in its tile, and History shows quiz, status and score with no sideways scroll', async (t) => {
  const s = await session(t, [APP, SHELL]);
  // The widest scores a quiz gives: three digits, and a decimal below zero.
  const scored = (score, max_score) => ({ ...results, attempt: { ...results.attempt, score, max_score } });
  const SCORES = { wide: scored(127, 246), negative: scored(-13.5, 24) };
  const longName = { ...history.attempts[3], id: 'a9', name: 'Chunking strategies for long technical documents with tables and code · Set 12' };
  for (const width of [320, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 844 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true });
    await context.route((url) => url.pathname.startsWith('/quiz/api/'), (route) => {
      const path = new URL(route.request().url()).pathname.slice('/quiz/api'.length);
      const [, id, part] = path.match(/^\/attempts\/(\w+)\/(results|marking)$/) ?? [];
      const body = SCORES[id] ? (part === 'results' ? SCORES[id] : markingOf(SCORES[id]))
        : path === '/attempts' ? { attempts: [...history.attempts, longName] } : API[path];
      return body ? route.fulfill({ json: body }) : route.fulfill({ status: 404, json: { error: 'not found' } });
    });
    const page = await context.newPage();
    /** The boxes of an element's own text as drawn, one per line. */
    const textBoxes = (locator) => locator.evaluateAll((els) => els.map((el) => {
      const range = document.createRange();
      range.selectNodeContents(el);
      const tile = el.parentElement.getBoundingClientRect();
      const boxes = [...range.getClientRects()].filter((b) => b.width > 0);
      return { text: el.textContent, lines: new Set(boxes.map((b) => Math.round(b.top))).size,
        left: Math.min(...boxes.map((b) => b.left)), right: Math.max(...boxes.map((b) => b.right)),
        top: Math.min(...boxes.map((b) => b.top)), tile: [tile.left, tile.right] };
    }));

    for (const id of ['a1', ...Object.keys(SCORES)]) {
      await page.goto(`${s.base}/quiz/results?attempt=${id}`, { waitUntil: 'load' });
      await page.waitForSelector('.stats .v');
      const values = await textBoxes(page.locator('.stats .v'));
      assert.equal(values.length, 3, `@${width} ${id}: three tiles`);
      for (const v of values) {
        assert.equal(v.lines, 1, `@${width} ${id}: "${v.text}" is one line`);
        assert.ok(v.left >= v.tile[0] - 0.5 && v.right <= v.tile[1] + 0.5, `@${width} ${id}: "${v.text}" stays inside its tile`);
      }
      assert.equal(new Set(values.map((v) => Math.round(v.top))).size, 1, `@${width} ${id}: the three tiles share one row`);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width, `@${width} ${id}: the page is no wider than the phone`);
    }

    await page.goto(`${s.base}/quiz/history`, { waitUntil: 'load' });
    await page.waitForSelector('.table td');
    const scroll = await page.locator('.table-scroll').evaluate((el) => [el.scrollWidth, el.clientWidth]);
    assert.equal(scroll[0], scroll[1], `@${width}: the history does not scroll sideways`);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width, `@${width}: history is no wider than the phone`);
    for (const row of await page.locator('.table tbody tr').all()) {
      for (const cell of await textBoxes(row.locator('td'))) {
        assert.ok(cell.left >= -0.5 && cell.right <= width + 0.5, `@${width}: "${cell.text}" is on screen`);
      }
    }
    await context.close();
  }
});

test('a set with nothing marked reads Not marked wherever its score shows: results, set card, history', async (t) => {
  const s = await session(t, [APP, SHELL]);
  const context = await browser.newContext();
  await answerApi(context);
  const page = await context.newPage();

  await page.goto(`${s.base}/quiz/results?attempt=a4`, { waitUntil: 'load' });
  await page.waitForSelector('.stats .v');
  const stats = await page.locator('.stats > div').evaluateAll((cells) => cells.map((c) => c.textContent));
  assert.deepEqual(stats, ['Not markedScore'], 'results: one Not marked cell, no 0 / 0, no percent, no marking label');
  assert.equal(await page.locator('.written-note.scoring').count(), 0, 'results: no scoring line where nothing is marked');

  await page.goto(`${s.base}/quiz`, { waitUntil: 'load' });
  await page.waitForSelector('.shead');
  await expandAll(page);
  const foot = (name) => page.locator('.set-card', { has: page.locator('h3', { hasText: new RegExp(`^${name}$`) }) }).locator('.foot').textContent();
  assert.equal(await foot('Set 3'), 'Last: Not marked', 'set card: an unmarked last attempt');
  assert.equal(await foot('RAG fundamentals · Set 1'), 'Last: 9.5 / 12', 'set card: a marked last attempt keeps its score');
  assert.equal(await foot('Set 4'), 'Last: 7 / 36 so far', 'set card: a last attempt with answers still to be marked says so far');

  await page.goto(`${s.base}/quiz/history`, { waitUntil: 'load' });
  await page.waitForSelector('.table td');
  // As laid out: the score, the counts on the line under it, then the retry.
  const scores = await page.locator('.table tbody tr td:last-child').allInnerTexts();
  assert.deepEqual(scores, ['—', '9.5 / 12', 'Not marked', '−13.5 / 24 so far\n2 awaiting · 1 couldn’t be marked\nRetry marking'],
    'history: the unmarked attempt reads Not marked, a provisional one says so far and how many answers await or couldn’t be marked, '
    + 'and offers the retry the server says it has');

  await context.close();
});

test('each written answer without a mark says which status it is in, in words, and the start page warns', async (t) => {
  const s = await session(t, [APP, SHELL]);
  const context = await browser.newContext();
  await answerApi(context);
  const page = await context.newPage();

  await page.goto(`${s.base}/quiz/results?attempt=a1`, { waitUntil: 'load' });
  await page.waitForSelector('.answer-block.model');
  const badges = await page.locator('.rq-head .mark.wait').allTextContents();
  assert.deepEqual(badges, ['Being marked · –/4', 'AI marking not set up · –/4', 'Marking paused · –/4',
    'Marking limit reached · –/4', 'Couldn’t be marked · –/4']);
  const note = await page.locator('.written-note.provisional').textContent();
  assert.equal(note, '1 written answer is being marked. 1 written answer is waiting: AI marking isn’t set up yet. '
    + '1 written answer is waiting: AI marking is paused. 1 written answer is waiting: the limit on AI marking has been reached. '
    + '1 written answer couldn’t be marked. This page updates by itself as marks arrive.');
  assert.deepEqual(await page.locator('.stats > div').evaluateAll((cells) => cells.map((c) => c.textContent)),
    ['2 / 32Score so far', '6%Percent', '1Unanswered'], 'the percentage tile is labelled Percent, not by the scoring rule');
  assert.equal(await page.locator('.written-note.scoring').textContent(), 'Scoring: negative marking',
    'the scoring rule is one line under the quiz title');
  const text = await page.locator('.frame').textContent();
  assert.doesNotMatch(text, /reload|counts nothing|marked so far|Awaiting evaluation/i);

  await page.goto(`${s.base}/quiz/set?id=2`, { waitUntil: 'load' });
  await page.waitForSelector('.intro .btn');
  assert.equal(await page.locator('.intro .written-note').textContent(),
    'The limit on AI marking has been reached for now. You can still take this quiz: your written answers will be saved and marked later.');
  assert.equal(await page.locator('.intro .btn').isEnabled(), true, 'the notice does not block Start');

  await context.close();
});

test('marks and score arrive on the open results page without a reload, and it stops asking when none is left', async (t) => {
  const s = await session(t, [APP, SHELL]);
  const context = await browser.newContext();
  // One answer being marked, then marked: the server's reading changes after the page has loaded.
  const waiting = { ...results, attempt: { ...results.attempt, score: 2, max_score: 8, awaiting_count: 1, unmarked_count: 0 },
    questions: [...results.questions.slice(0, 2), writtenResult(14, WAITING[0][1], { marking_status: 'being_marked' })] };
  const done = { ...waiting, attempt: { ...waiting.attempt, score: 5, awaiting_count: 0, provisional: false },
    questions: [...waiting.questions.slice(0, 2), writtenResult(14, WAITING[0][1], { evaluation: 'marked', awarded_points: 3, feedback: FEEDBACK })] };
  let now = waiting;
  const asked = { results: 0, marking: 0, other: [] };
  await context.route((url) => url.pathname.startsWith('/quiz/api/'), (route) => {
    const path = new URL(route.request().url()).pathname.slice('/quiz/api'.length);
    assert.equal(route.request().method(), 'GET', 'watching the page only ever reads');
    if (path === '/attempts/a1/results') { asked.results += 1; return route.fulfill({ json: now }); }
    if (path === '/attempts/a1/marking') { asked.marking += 1; return route.fulfill({ json: markingOf(now) }); }
    if (path !== '/me') asked.other.push(path);
    return route.fulfill({ json: me });
  });
  const page = await context.newPage();
  let loads = 0;
  page.on('load', () => { loads += 1; });

  await page.goto(`${s.base}/quiz/results?attempt=a1`, { waitUntil: 'load' });
  await page.waitForSelector('.rq-head .mark.wait');
  assert.equal(await page.locator('.rq-head .mark.wait').textContent(), 'Being marked · –/4');
  assert.equal(await page.locator('.stats > div').first().textContent(), '2 / 8Score so far');
  await page.evaluate(() => { window.__sameDocument = true; });

  now = done;                                    // the mark is written, by the trigger, not by this page
  await page.waitForSelector('.rq-head .mark.part', { timeout: 15_000 });
  assert.equal(await page.locator('.rq-head .mark.part').textContent(), 'AI-marked · 3/4');
  assert.equal(await page.locator('.stats > div').first().textContent(), '5 / 8Score');
  assert.equal(await page.locator('.answer-block.feedback .typed').textContent(), FEEDBACK);
  assert.equal(await page.locator('.written-note.provisional').count(), 0, 'nothing is left to say above the score');
  assert.equal(await page.evaluate(() => window.__sameDocument), true, 'the document was not reloaded');
  assert.equal(loads, 1);
  assert.equal(asked.results, 1, 'the full results are read once');

  const marking = asked.marking;
  await page.waitForTimeout(7_000);              // longer than one 5 s wait
  assert.equal(asked.marking, marking, 'with every answer marked it asks no more');
  // The banner's one read when the page opened (ADR 0033). It shows nothing, so it is not asked again.
  assert.deepEqual(asked.other, ['/alerts']);

  await context.close();
});

test('History fits from 320 px to desktop: the score on one line, the counts under it and whole, then the retry', async (t) => {
  const s = await session(t, [APP, SHELL]);
  // The longest lines History can show: a long quiz name, and a score below zero with decimals,
  // two-digit counts of both kinds and the retry.
  const longName = { ...history.attempts[1], id: 'a8', name: 'Chunking strategies for long technical documents with tables and code · Set 12' };
  const worst = { ...history.attempts[3], id: 'a9', score: -127.5, max_score: 246, awaiting_count: 12, unmarked_count: 11, ask_again_count: 11 };
  for (const width of [320, 390, 640, 641, 768, 769, 1024, 1280]) {
    const phone = width < 600;
    const context = await browser.newContext({ viewport: { width, height: 844 }, deviceScaleFactor: 2, isMobile: phone, hasTouch: phone });
    await context.route((url) => url.pathname.startsWith('/quiz/api/'), (route) => {
      const path = new URL(route.request().url()).pathname.slice('/quiz/api'.length);
      const body = path === '/attempts' ? { attempts: [...history.attempts, longName, worst] } : API[path];
      return body ? route.fulfill({ json: body }) : route.fulfill({ status: 404, json: { error: 'not found' } });
    });
    const page = await context.newPage();
    await page.goto(`${s.base}/quiz/history`, { waitUntil: 'load' });
    await page.waitForSelector('.table td');
    const scroll = await page.locator('.table-scroll').evaluate((el) => [el.scrollWidth, el.clientWidth]);
    assert.equal(scroll[0], scroll[1], `@${width}: the history does not scroll sideways`);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width, `@${width}: history is no wider than the window`);
    const rows = await page.locator('.table tbody tr').evaluateAll((trs) => trs.map((tr) => {
      /** The lines an element's text is drawn on, and its box. */
      const drawn = (el) => {
        if (!el) return null;
        const range = document.createRange();
        range.selectNodeContents(el);
        const boxes = [...range.getClientRects()].filter((b) => b.width > 0);
        return { text: el.textContent, lines: new Set(boxes.map((b) => Math.round(b.top))).size,
          top: Math.min(...boxes.map((b) => b.top)), left: Math.min(...boxes.map((b) => b.left)),
          right: Math.max(...boxes.map((b) => b.right)) };
      };
      const cells = [...tr.querySelectorAll('td')];
      return { name: drawn(cells[0].querySelector('a')), nameCell: cells[0].getBoundingClientRect().width,
        status: drawn(cells[3]), score: drawn(tr.querySelector('.attempt-score')),
        counts: [...tr.querySelectorAll('.attempt-counts > span')].map(drawn), retry: drawn(tr.querySelector('.retry-row')) };
    }));
    for (const row of rows) {
      const at = `@${width} "${row.name.text}"`;
      for (const part of [row.name, row.status, row.score, ...row.counts, row.retry]) {
        if (part) assert.ok(part.left >= -0.5 && part.right <= width + 0.5, `${at}: "${part.text}" is on screen`);
      }
      if (row.score) assert.equal(row.score.lines, 1, `${at}: the score "${row.score.text}" is one line`);
      for (const count of row.counts) assert.equal(count.lines, 1, `${at}: "${count.text}" is not broken`);
      if (row.counts.length) assert.ok(row.counts[0].top > row.score.top, `${at}: the counts are under the score`);
      if (row.retry) assert.ok(row.retry.top > row.counts.at(-1).top, `${at}: the retry is under the counts`);
    }
    const last = rows.at(-1);
    assert.deepEqual([last.score.text, last.counts.map((c) => c.text), last.retry.text],
      ['−127.5 / 246 so far', ['12 awaiting ·', '11 couldn’t be marked'], 'Retry marking']);
    if (width >= 1024) {
      // As a table, the quiz name keeps room to read beside the widest score cell there is: the
      // longest name takes two lines, where one long score line left it eight.
      assert.ok(rows.at(-2).name.lines <= 2, `@${width}: the long quiz name is ${rows.at(-2).name.lines} lines`);
      assert.ok(rows.at(-2).nameCell >= 300, `@${width}: the name column is ${Math.round(rows.at(-2).nameCell)} px`);
    }
    await context.close();
  }
});

test('on a phone a result’s option keeps the row for its text: the "your pick" tag is under it', async (t) => {
  const s = await session(t, [APP, SHELL]);
  for (const [width, beside] of [[320, false], [390, false], [1280, true]]) {
    const context = await browser.newContext({ viewport: { width, height: 844 }, deviceScaleFactor: 2, isMobile: !beside, hasTouch: !beside });
    await answerApi(context);
    const page = await context.newPage();
    await page.goto(`${s.base}/quiz/results?attempt=a1`, { waitUntil: 'load' });
    await page.waitForSelector('.ropt .tag');
    const options = await page.locator('.ropt').evaluateAll((els) => els.map((el) => {
      const text = el.children[1].getBoundingClientRect();
      const tag = el.querySelector('.tag');
      const box = tag.getBoundingClientRect();
      return { tag: tag.textContent, shown: box.width > 0,
        inner: el.getBoundingClientRect().right - parseFloat(getComputedStyle(el).paddingRight),
        text: [text.left, text.right, text.bottom], tagBox: [box.left, box.right, box.top] };
    }));
    const tagged = options.filter((o) => o.tag);
    assert.ok(tagged.length >= 2, 'the fixture has options with a tag');
    for (const o of tagged) {
      if (beside) assert.ok(o.tagBox[0] >= o.text[1] - 0.5, `@${width}: "${o.tag}" is beside the text`);
      else {
        assert.ok(o.tagBox[2] >= o.text[2] - 0.5, `@${width}: "${o.tag}" is under the text`);
        assert.ok(Math.abs(o.tagBox[0] - o.text[0]) < 1, `@${width}: "${o.tag}" starts where the text does`);
        assert.ok(o.text[1] >= o.inner - 1, `@${width}: the text of "${o.tag}" runs to the row's right edge`);
      }
    }
    for (const o of options.filter((x) => !x.tag)) assert.equal(o.shown && !beside, false, `@${width}: an empty tag takes no line`);
    await context.close();
  }
});

test('an answer that couldn’t be marked offers Retry marking; a click shows Being marked and the mark arrives with no reload', async (t) => {
  const s = await session(t, [APP, SHELL]);
  const context = await browser.newContext({ timezoneId: 'Asia/Kolkata', locale: 'en-AU' });
  // The server's side of it: answer 21 has one try left, 22 none until midnight UTC, 23 is too long.
  let now = retryResults;
  const withAnswer = (r, id, change) => ({ ...r, questions: r.questions.map((q) => (q.id === id ? { ...q, ...change } : q)) });
  const posts = [];
  let refuse = null;
  await context.route((url) => url.pathname.startsWith('/quiz/api/'), (route) => {
    const path = new URL(route.request().url()).pathname.slice('/quiz/api'.length);
    if (route.request().method() === 'POST') {
      posts.push(path);
      if (refuse) return route.fulfill({ json: { waiting_again: [], refused: { 21: refuse }, marking: markingOf(now) } });
      // Accepted: the answer waits again, with nothing marked yet. The response does not wait for the mark.
      now = withAnswer({ ...now, attempt: { ...now.attempt, awaiting_count: 1, unmarked_count: 2 } }, 21,
        { evaluation: 'awaiting', marking_status: 'being_marked', ask_again: null });
      return route.fulfill({ json: { waiting_again: [21], refused: {}, marking: markingOf(now) } });
    }
    if (path === '/attempts/a5/results') return route.fulfill({ json: now });
    if (path === '/attempts/a5/marking') return route.fulfill({ json: markingOf(now) });
    return route.fulfill({ json: me });
  });
  const page = await context.newPage();
  let loads = 0;
  page.on('load', () => { loads += 1; });
  const card = (n) => page.locator('.card.rq').nth(n);

  await page.goto(`${s.base}/quiz/results?attempt=a5`, { waitUntil: 'load' });
  await page.waitForSelector('.retry .btn');
  assert.deepEqual(await page.locator('.rq-head .mark.wait').allTextContents(), Array(3).fill('Couldn’t be marked · –/4'));
  assert.equal(await page.locator('.written-note.provisional').textContent(), '3 written answers couldn’t be marked.',
    'nothing is awaiting, so the page is not asking and does not say it updates by itself');
  // One button, on the answer with a try left; the other two say why they have none.
  assert.equal(await page.locator('.retry .btn').count(), 1);
  assert.equal(await card(1).locator('.retry').textContent(), 'Retry marking1 try left today');
  assert.match((await card(2).textContent()).replace(/\s/g, ' '),
    /All 5 tries for this answer are used for today\. You can retry from Sat 5:30 am\./, 'the return time is in the reader’s own time');
  assert.match(await card(3).textContent(), /This answer is too long to be marked\./);

  // Refused because marking cannot run now: said under the answer, and the try is still there.
  refuse = 'paused';
  await card(1).locator('.retry .btn').click();
  await page.waitForFunction(() => document.querySelector('.card.rq [role="status"]')?.textContent);
  assert.equal(await card(1).locator('[role="status"]').textContent(),
    'AI marking is paused for now, so this answer can’t be retried now. No try was used.');
  assert.equal(await card(1).locator('.retry').textContent(), 'Retry marking1 try left today');

  // Accepted: "Being marked" at once, and the page starts asking again though it had stopped.
  refuse = null;
  await card(1).locator('.retry .btn').click();
  await card(1).locator('.rq-head .mark', { hasText: 'Being marked' }).waitFor();
  assert.equal(await card(1).locator('.rq-head .mark').textContent(), 'Being marked · –/4');
  assert.equal(await card(1).locator('.retry').count(), 0, 'an answer being marked has no retry');
  assert.equal(await page.locator('.written-note.provisional').textContent(),
    '1 written answer is being marked. 2 written answers couldn’t be marked. This page updates by itself as marks arrive.');
  assert.deepEqual(posts, Array(2).fill('/attempts/a5/answers/21/retry-marking'));

  // The mark is written by the run the retry started, not by this page; the page picks it up.
  now = withAnswer({ ...now, attempt: { ...now.attempt, score: 4, awaiting_count: 0 } }, 21,
    { evaluation: 'marked', marking_status: null, awarded_points: 3, feedback: FEEDBACK });
  await page.waitForSelector('.rq-head .mark.part', { timeout: 15_000 });
  assert.equal(await card(1).locator('.rq-head .mark').textContent(), 'AI-marked · 3/4');
  assert.equal(await page.locator('.stats > div').first().textContent(), '4 / 16Score so far');
  assert.equal(loads, 1, 'the page was not reloaded');
  assert.equal(posts.length, 2);

  await context.close();
});

test('History’s Retry marking retries the attempt once and opens its results, which say what was refused', async (t) => {
  const s = await session(t, [APP, SHELL]);
  const context = await browser.newContext();
  const posts = [];
  await context.route((url) => url.pathname.startsWith('/quiz/api/'), async (route) => {
    const path = new URL(route.request().url()).pathname.slice('/quiz/api'.length);
    if (route.request().method() === 'POST') {
      posts.push(path);
      await new Promise((r) => setTimeout(r, 300));          // long enough for a second press to land
      return route.fulfill({ json: { waiting_again: [], refused: { 21: 'limit_reached' }, marking: markingOf(retryResults) } });
    }
    const body = path === '/attempts' ? { attempts: [{ ...history.attempts[3], id: 'a5' }, history.attempts[1]] } : API[path];
    return body ? route.fulfill({ json: body }) : route.fulfill({ status: 404, json: { error: 'not found' } });
  });
  const page = await context.newPage();
  await page.goto(`${s.base}/quiz/history`, { waitUntil: 'load' });
  await page.waitForSelector('.table td');
  // Only the attempt the server says has an answer to retry now carries the button.
  assert.equal(await page.locator('.table .retry-row').count(), 1);
  const button = page.locator('.table tbody tr').first().locator('.retry-row');
  assert.equal(await button.textContent(), 'Retry marking');
  await button.click();
  await button.click({ force: true }).catch(() => {});       // a double press: the button is waiting for the first
  await page.waitForURL(/\/quiz\/results\/?\?attempt=a5/);
  await page.waitForSelector('.retry .btn');
  assert.deepEqual(posts, ['/attempts/a5/retry-marking'], 'one request for the attempt, whatever the presses');
  assert.equal(await page.locator('.card.rq').nth(1).locator('[role="status"]').textContent(),
    'The limit on AI marking has been reached for now, so this answer can’t be retried now. No try was used.');
  await context.close();
});

test('the admin’s list names each answer that couldn’t be marked, and its retry says what it did', async (t) => {
  const s = await session(t, [APP, SHELL]);
  const context = await browser.newContext();
  const posts = [];
  await context.route((url) => url.pathname.startsWith('/quiz/api/'), (route) => {
    const path = new URL(route.request().url()).pathname.slice('/quiz/api'.length);
    if (route.request().method() === 'POST') {
      posts.push(path);
      const [, ...left] = adminEvaluators.queue.unmarked_answers;
      return route.fulfill({ json: { ...adminEvaluators,
        queue: { ...adminEvaluators.queue, awaiting: 4, unmarked: 2, unmarked_answers: left },
        retry: { attempt_id: 'a5', question_id: 21, refused: null, waits_for: 'paused' } } });
    }
    return route.fulfill({ json: API[path] ?? me });
  });
  const page = await context.newPage();
  await page.goto(`${s.base}/quiz/admin/evaluators`, { waitUntil: 'load' });
  const section = page.locator('.ev-list').last();
  await section.locator('.ev-entry').first().waitFor();
  const items = await section.locator('.ev-entry').allTextContents();
  assert.equal(items.length, 3);
  for (const part of ['Chunking strategies for long technical documents · Set 12 · Question 7', WAITING[0][1],
    'Aarav Krishnamurthy-Venkataraman (a.reader.with.a.very.long.address@students.example.com)', 'invalid reply', '3 calls']) {
    assert.ok(items[0].includes(part), `the first answer names "${part}"`);
  }
  assert.ok(items[1].includes('b@example.com · since') && items[1].includes('provider error · 6 calls'));
  // An answer too long to send has no retry: its reason is still there, the button is not.
  assert.ok(items[2].includes('c@example.com · since') && items[2].includes('too long to evaluate · 0 calls'));
  assert.deepEqual(await section.locator('.ev-entry').evaluateAll((els) => els.map((el) => el.querySelectorAll('button').length)),
    [1, 1, 0]);
  assert.equal(await page.getByRole('button', { name: 'Retry marking' }).count(), 2);
  await section.locator('.ev-entry').first().getByRole('button', { name: 'Retry marking' }).click();
  await page.waitForFunction(() => document.querySelector('.ev-retried')?.textContent);
  assert.equal(await page.locator('.ev-retried').textContent(),
    'Chunking strategies for long technical documents · Set 12 · Question 7: Set to be marked again. '
    + 'Marking cannot take it now (Marking paused); it is marked when that clears.');
  assert.deepEqual(posts, ['/admin/attempts/a5/answers/21/retry-marking']);
  assert.equal(await page.locator('.ev-list').last().locator('.ev-entry').count(), 2, 'the answer is no longer in the list');
  await context.close();
});

test('the admin saves a monthly cap of 0 as a cap of nothing, not as no cap, and the page shows it', async (t) => {
  const s = await session(t, [APP, SHELL]);
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  // The server's side is a stand-in that answers as the real one does for the cap it is sent
  // (backend/test/test_alerts.py, SpendingCapOfZeroTest, has the real one): a cap of 0 has no
  // room, so the entry is passed over; no cap (null) has no limit.
  const puts = [];
  let state = adminEvaluators;
  await context.route((url) => url.pathname.startsWith('/quiz/api/'), (route) => {
    const path = new URL(route.request().url()).pathname.slice('/quiz/api'.length);
    if (route.request().method() === 'PUT') {
      const body = route.request().postDataJSON();
      puts.push([path, body]);
      const cap = body.monthly_cap_usd;
      state = { ...state, entries: state.entries.map((e) => (path !== `/admin/evaluators/${e.id}` ? e : { ...e,
        monthly_cap_usd: cap, left_of_cap_usd: cap === null ? null : Math.max(0, cap - e.spent_usd),
        usable: cap === null || cap > e.spent_usd, problem: cap === null || cap > e.spent_usd ? null : 'monthly cap reached' })) };
      return route.fulfill({ json: state });
    }
    return route.fulfill({ json: path === '/admin/evaluators' ? state : API[path] ?? me });
  });
  const page = await context.newPage();
  await page.goto(`${s.base}/quiz/admin/evaluators`, { waitUntil: 'load' });
  // The second entry has no cap: an empty field, and "No cap" in its line.
  const entry = page.locator('.ev-list').first().locator('.ev-entry').nth(1);
  await entry.waitFor();
  const cap = entry.getByLabel('Monthly cap, USD (empty: none)');
  const save = entry.getByRole('button', { name: 'Save' });
  assert.equal(await cap.inputValue(), '');
  assert.match(await entry.locator('.ev-sub').first().textContent(), /· No cap$/);
  assert.equal(await entry.locator('.chip').textContent(), 'usable');

  await cap.fill('0');
  await save.click();
  await page.waitForFunction(() => document.querySelectorAll('.ev-list')[0].querySelectorAll('.ev-entry')[1]
    .querySelector('.chip').textContent.includes('monthly cap reached'));
  assert.deepEqual(puts, [['/admin/evaluators/2', { monthly_cap_usd: 0, input_price_per_mtok: 2, output_price_per_mtok: 10 }]]);
  assert.equal(await cap.inputValue(), '0', 'the field shows the 0 that was saved');
  assert.match(await entry.locator('.ev-sub').first().textContent(), /· \$0\.00 left of a \$0\.00 cap$/);
  assert.equal(await entry.locator('.chip').textContent(), 'monthly cap reached · passed over');
  assert.ok(await save.isDisabled(), 'nothing is left to save');

  // Emptied again, it is no cap.
  await cap.fill('');
  await save.click();
  await page.waitForFunction(() => document.querySelectorAll('.ev-list')[0].querySelectorAll('.ev-entry')[1]
    .querySelector('.chip').textContent === 'usable');
  assert.deepEqual(puts[1], ['/admin/evaluators/2', { monthly_cap_usd: null, input_price_per_mtok: 2, output_price_per_mtok: 10 }]);
  assert.equal(await cap.inputValue(), '');
  assert.match(await entry.locator('.ev-sub').first().textContent(), /· No cap$/);
  await context.close();
});

test('a model answer that is one long unbroken string wraps inside its card at 1280 and 390 px', async (t) => {
  const s = await session(t, [APP, SHELL]);
  for (const width of [1280, 390]) {
    const phone = width < 700;
    const context = await browser.newContext({ viewport: { width, height: 844 }, deviceScaleFactor: 2, isMobile: phone, hasTouch: phone });
    await answerApi(context);
    const page = await context.newPage();
    await page.goto(`${s.base}/quiz/results?attempt=a6`, { waitUntil: 'load' });
    await page.waitForSelector('.answer-block.model');
    const box = await page.locator('.answer-block.model').evaluate((el) => {
      const text = el.querySelector('p') ?? el.lastElementChild;
      const range = document.createRange();
      range.selectNodeContents(text);
      const lines = [...range.getClientRects()].filter((b) => b.width > 0);
      return { card: el.closest('.card').getBoundingClientRect().right, block: el.getBoundingClientRect().right,
        text: Math.max(...lines.map((b) => b.right)), lines: new Set(lines.map((b) => Math.round(b.top))).size,
        chars: text.textContent.length };
    });
    assert.equal(box.chars, UNBROKEN.length, `@${width}: the whole model answer is on the page`);
    assert.ok(box.lines > 10, `@${width}: the string is broken over lines (${box.lines})`);
    assert.ok(box.text <= box.block + 0.5, `@${width}: the text ends at ${box.text}, inside its block (${box.block})`);
    assert.ok(box.block <= box.card + 0.5, `@${width}: the block ends at ${box.block}, inside its card (${box.card})`);
    const m = await measure(page, width);
    assert.equal(m.widest, null, `@${width}: nothing reaches past the page's right edge`);
    if (phone) assert.equal(m.scrollWidth, width, `@${width}: the page is no wider than the phone`);
    else assert.ok(m.scrollWidth <= width, `@${width}: the page does not scroll sideways (${m.scrollWidth})`);
    await context.close();
  }
});

test('a marking alert shows as a banner with a link to its results, can be dismissed, and goes by itself', async (t) => {
  const s = await session(t, [APP, SHELL]);
  for (const width of [1280, 390]) {
    const phone = width < 700;
    const context = await browser.newContext({ viewport: { width, height: 844 }, deviceScaleFactor: 2, isMobile: phone, hasTouch: phone });
    // The server's side of it: what GET /alerts gives now, and what a dismissal leaves.
    let shown = alerts.alerts;
    const posts = [];
    await context.route((url) => url.pathname.startsWith('/quiz/api/'), (route) => {
      const path = new URL(route.request().url()).pathname.slice('/quiz/api'.length);
      if (route.request().method() === 'POST') {
        posts.push(path);
        const [, id, kind] = path.match(/^\/attempts\/(\w+)\/alerts\/(\w+)\/dismiss$/);
        shown = shown.filter((a) => !(a.attempt_id === id && a.kind === kind));
        return route.fulfill({ json: { alerts: shown } });
      }
      if (path === '/alerts') return route.fulfill({ json: { alerts: shown } });
      const body = API[path];
      return body ? route.fulfill({ json: body }) : route.fulfill({ status: 404, json: { error: 'not found' } });
    });
    const page = await context.newPage();
    const banners = page.locator('.alerts .alert');
    const PAUSED = 'Marking paused3 of your answers in Chunking strategies for long technical documents with tables and code · Set 12 '
      + 'aren’t marked yet. Your answers are saved, and they’ll be marked automatically when marking resumes.';
    const COULD_NOT = 'Couldn’t be marked1 of your answers in Embeddings and vector space · Set 1 couldn’t be marked. '
      + 'Your answers are saved, and you can retry marking from your results where that’s possible.';

    // On the quiz home and in History: both banners, each with its words, its link and Dismiss.
    for (const [path, ready] of [['/quiz', '.shead'], ['/quiz/history', '.table td']]) {
      await page.goto(`${s.base}${path}`, { waitUntil: 'load' });
      await page.waitForSelector(ready);
      await banners.first().waitFor();
      assert.deepEqual(await page.locator('.alert .alert-body').allTextContents(), [PAUSED, COULD_NOT], `@${width} ${path}`);
      assert.deepEqual(await page.locator('.alert a.btn').evaluateAll((els) => els.map((a) => [a.textContent, a.getAttribute('href')])),
        [['See your results', '/quiz/results?attempt=a1'], ['See your results', '/quiz/results?attempt=a5']], `@${width} ${path}`);
      assert.deepEqual(await page.locator('.alert button').allTextContents(), ['Dismiss', 'Dismiss']);
      const m = await measure(page, width);
      assert.equal(m.widest, null, `@${width} ${path}: nothing reaches past the page's right edge`);
      // Beside the words on a desktop; under them on a phone, side by side and tall enough to tap.
      for (const box of await banners.evaluateAll((els) => els.map((el) => {
        const words = el.querySelector('.alert-body').getBoundingClientRect();
        const buttons = [...el.querySelectorAll('.alert-actions .btn')].map((b) => b.getBoundingClientRect());
        // Where each button's own text is drawn: the link is an <a> and Dismiss a <button>.
        const texts = [...el.querySelectorAll('.alert-actions .btn')].map((b) => {
          const range = document.createRange();
          range.selectNodeContents(b);
          const r = range.getBoundingClientRect();
          return [r.top, r.bottom];
        });
        return { words: [words.right, words.bottom], buttons: buttons.map((b) => [b.left, b.top, b.height]), texts };
      }))) {
        assert.equal(new Set(box.buttons.map((b) => Math.round(b[1]))).size, 1, `@${width} ${path}: the two buttons share a row`);
        const [link, dismiss] = box.texts;
        assert.ok(Math.abs(link[0] - dismiss[0]) < 0.05 && Math.abs(link[1] - dismiss[1]) < 0.05,
          `@${width} ${path}: "Dismiss" sits on the same line as "See your results" (${JSON.stringify(box.texts)})`);
        if (phone) {
          assert.ok(box.buttons.every((b) => b[1] >= box.words[1] - 0.5 && b[2] >= 44), `@${width} ${path}: buttons under the words, 44 px tall`);
        } else assert.ok(box.buttons.every((b) => b[0] >= box.words[0] - 0.5), `@${width} ${path}: buttons beside the words`);
      }
    }

    // The link opens that attempt's results. That page does not show the banner about its own
    // quiz, which the note under its title already says; the banner about the other quiz stays.
    await page.locator('.alert a.btn').first().click();
    await page.waitForURL(/\/quiz\/results\/?\?attempt=a1/);
    await page.waitForSelector('.answer-block.model');
    await banners.first().waitFor();
    assert.deepEqual(await page.locator('.alert .alert-body').allTextContents(), [COULD_NOT], `@${width}: results of a1`);
    assert.deepEqual(await page.locator('.alert-actions .btn').evaluateAll((els) => els.map((b) => [b.textContent, b.getAttribute('href')])),
      [['See your results', '/quiz/results?attempt=a5'], ['Dismiss', null]], `@${width}: results of a1`);
    assert.match(await page.locator('.written-note.provisional').textContent(), /marked/, `@${width}: the page's own note stands`);

    // Dismissed: gone at once, the server is told which one, and it stays gone on the next page,
    // where the banner about the first quiz shows again.
    await banners.first().getByRole('button', { name: 'Dismiss' }).click();
    await page.waitForFunction(() => document.querySelectorAll('.alerts .alert').length === 0);
    assert.deepEqual(posts, ['/attempts/a5/alerts/could_not_be_marked/dismiss']);
    await page.goto(`${s.base}/quiz/history`, { waitUntil: 'load' });
    await page.waitForSelector('.table td');
    await banners.first().waitFor();
    assert.deepEqual(await page.locator('.alert .alert-body').allTextContents(), [PAUSED], `@${width}: the dismissed banner does not come back`);

    // The problem ends (the server no longer lists the alert): the banner goes without a click
    // or a reload, the next time the page asks.
    let loads = 0;
    page.on('load', () => { loads += 1; });
    shown = [];
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await page.waitForFunction(() => document.querySelectorAll('.alerts .alert').length === 0);
    assert.equal(await page.locator('.alerts').count(), 0, `@${width}: no empty banner area is left`);
    assert.deepEqual([loads, posts.length], [0, 1], `@${width}: no reload and no further write`);
    await context.close();
  }
});

test('long feedback shows its first lines with Show more and opens to all of it with Show less; short feedback has no control', async (t) => {
  const s = await session(t, [APP, SHELL]);
  /** How one answer's feedback is drawn: its text, how much of it shows, and its control. */
  const drawn = (page, n) => page.locator('.answer-block.feedback').nth(n).evaluate((block) => {
    const text = block.querySelector('.typed');
    const more = block.querySelector('.more');
    const line = parseFloat(getComputedStyle(text).lineHeight);
    const box = more?.getBoundingClientRect();
    return {
      text: text.textContent, id: text.id, lines: Math.round(text.clientHeight / line), hidden: text.scrollHeight - text.clientHeight,
      more: more && { tag: more.tagName, type: more.type, label: more.textContent, expanded: more.getAttribute('aria-expanded'),
        controls: more.getAttribute('aria-controls'), tabIndex: more.tabIndex, height: box.height,
        under: box.top >= text.getBoundingClientRect().bottom - 0.5, inside: box.bottom <= block.getBoundingClientRect().bottom + 0.5,
        focused: document.activeElement === more },
    };
  });
  const SCREENS = [
    { name: 'phone', lines: 6, context: { viewport: { width: 390, height: 844 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true } },
    { name: 'desktop', lines: 4, context: { viewport: { width: 1280, height: 900 } } },
  ];
  for (const theme of THEMES) {
    for (const screen of SCREENS) {
      const at = `${theme} ${screen.name}`;
      const context = await browser.newContext(screen.context);
      await context.addInitScript((id) => { try { localStorage.setItem('site-theme', id); } catch {} }, theme);
      await answerApi(context);
      // Next's prefetch of the quiz home, held open: the export writes index.txt, not quiz.txt, so it
      // is always a 404 in the console (the hydration tests hold prefetches too).
      await context.route((url) => url.pathname === '/quiz.txt', () => {});
      const page = await context.newPage();
      const problems = [];
      page.on('console', (message) => { if (message.type() === 'error') problems.push(`${message.text()} (${message.location().url})`); });
      page.on('pageerror', (error) => problems.push(String(error)));
      await page.goto(`${s.base}/quiz/results?attempt=a7`, { waitUntil: 'load' });
      await page.waitForSelector('.answer-block.feedback .more');
      assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), theme);
      const { width } = screen.context.viewport;
      const fits = async (when) => {
        const m = await measure(page, width);
        assert.deepEqual([m.scrollWidth, m.widest], [width, null], `${at}, ${when}: the page is as wide as the screen`);
      };

      // Long: its first lines, the rest hidden but in the page, and a real button under it that
      // names the text it opens and says that it is closed.
      const closed = await drawn(page, 0);
      assert.equal(closed.text, LONG_FEEDBACK, `${at}: the whole text is in the page`);
      assert.equal(closed.lines, screen.lines, `${at}: the first ${screen.lines} lines show`);
      assert.ok(closed.hidden > 50, `${at}: the rest is hidden (${closed.hidden} px)`);
      assert.deepEqual(
        [closed.more.tag, closed.more.type, closed.more.label, closed.more.expanded, closed.more.tabIndex],
        ['BUTTON', 'button', 'Show more', 'false', 0], at);
      assert.ok(closed.id && closed.more.controls === closed.id, `${at}: the button names the text it opens`);
      assert.ok(closed.more.under && closed.more.inside, `${at}: the button is under the text, inside the block`);
      if (screen.name === 'phone') assert.ok(closed.more.height >= 44, `${at}: tall enough to tap (${closed.more.height} px)`);
      await fits('closed');

      // Opened from the keyboard: everything, "Show less", and the focus stays on the button.
      const button = page.locator('.answer-block.feedback').first().locator('.more');
      await button.focus();
      await page.keyboard.press('Enter');
      const open = await drawn(page, 0);
      assert.deepEqual([open.text, open.hidden, open.more.label, open.more.expanded, open.more.focused],
        [LONG_FEEDBACK, 0, 'Show less', 'true', true], `${at}: opened`);
      assert.ok(open.lines > screen.lines + 1, `${at}: all ${open.lines} lines show`);
      await fits('open');
      await page.keyboard.press('Space');
      const again = await drawn(page, 0);
      assert.deepEqual([again.lines, again.more.label, again.more.expanded, again.more.focused],
        [screen.lines, 'Show more', 'false', true], `${at}: closed again`);
      // A screen reader finds it by its name and state.
      assert.equal(await page.getByRole('button', { name: 'Show more', expanded: false }).count() >= 1, true, at);

      // By a tap or a click too.
      await button.click();
      assert.equal((await drawn(page, 0)).more.label, 'Show less', `${at}: opened by a press`);
      await button.click();
      assert.equal((await drawn(page, 0)).more.label, 'Show more', `${at}: closed by a press`);

      // Short: all of it, and no control. The one in between is long where a line holds little.
      const short = await drawn(page, 2);
      assert.deepEqual([short.text, short.hidden, short.more], [SHORT_FEEDBACK, 0, null], `${at}: short feedback`);
      const middle = await drawn(page, 1);
      assert.equal(middle.text, MIDDLE_FEEDBACK);
      assert.equal(middle.more?.label ?? null, screen.name === 'phone' ? 'Show more' : null, `${at}: decided by what fits, not by a count`);
      assert.deepEqual(problems, [], `${at}: no error in the console`);
      await context.close();
    }
  }

  // The same page made narrower and wider again, without a reload: the control comes and goes
  // with what fits, and an opened text stays open.
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  await answerApi(context);
  const page = await context.newPage();
  await page.goto(`${s.base}/quiz/results?attempt=a7`, { waitUntil: 'load' });
  await page.waitForSelector('.answer-block.feedback .more');
  const controls = () => page.locator('.answer-block.feedback').evaluateAll((blocks) =>
    blocks.map((block) => block.querySelector('.more')?.textContent ?? null));
  assert.deepEqual(await controls(), ['Show more', null, null]);
  await page.locator('.answer-block.feedback .more').first().click();
  await page.setViewportSize({ width: 400, height: 900 });
  await page.waitForFunction(() => document.querySelectorAll('.answer-block.feedback .more').length === 2);
  assert.deepEqual(await controls(), ['Show less', 'Show more', null]);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.waitForFunction(() => document.querySelectorAll('.answer-block.feedback .more').length === 1);
  assert.deepEqual(await controls(), ['Show less', null, null]);
  await context.close();
});

test('a page that showed a marking alert asks a few more times after an empty read, and one that never did does not', async (t) => {
  const s = await session(t, [APP, SHELL]);
  const context = await browser.newContext({ viewport: { width: 1280, height: 844 } });
  let shown = [];
  let asked = 0;
  await context.route((url) => url.pathname.startsWith('/quiz/api/'), (route) => {
    const path = new URL(route.request().url()).pathname.slice('/quiz/api'.length);
    if (path === '/alerts') { asked += 1; return route.fulfill({ json: { alerts: shown } }); }
    const body = API[path];
    return body ? route.fulfill({ json: body }) : route.fulfill({ status: 404, json: { error: 'not found' } });
  });
  const page = await context.newPage();
  await page.clock.install();
  let loads = 0;
  page.on('load', () => { loads += 1; });
  const banners = page.locator('.alerts .alert');
  const minutePasses = async () => {
    await page.clock.runFor(60_000);
    await page.waitForTimeout(150);
  };

  await page.goto(`${s.base}/quiz/history`, { waitUntil: 'load' });
  await page.waitForSelector('.table td');
  for (let minute = 0; minute < 3; minute += 1) await minutePasses();
  assert.equal(asked, 1, 'a page that has shown no banner asks once');

  shown = alerts.alerts.slice(0, 1);
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await banners.first().waitFor();
  assert.equal(asked, 2);

  shown = [];
  await minutePasses();
  await banners.first().waitFor({ state: 'detached' });
  assert.equal(asked, 3);

  shown = alerts.alerts.slice(0, 1);
  await minutePasses();
  await banners.first().waitFor();
  assert.deepEqual([asked, await banners.count(), loads], [4, 1, 1], 'it is back at the next read, with no reload');

  shown = [];
  await minutePasses();
  await banners.first().waitFor({ state: 'detached' });
  assert.equal(asked, 5);
  for (let minute = 0; minute < 8; minute += 1) await minutePasses();
  assert.equal(asked, 10, 'five more reads that show nothing, and then no more');
  await context.close();
});
