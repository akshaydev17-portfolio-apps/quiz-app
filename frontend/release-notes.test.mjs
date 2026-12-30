// Run: node --test release-notes.test.mjs   (npm run test:worker)
//
// The release-notes page as the Worker answers it, under Node, against stand-ins for the
// switch store and for site-shell. The store in Cloudflare is never touched: these tests
// run with no account.
//
// What is read here: the tool's provider file as it was copied (its bytes are held), what
// worker.js hands env.SHELL.releaseNotes() for /quiz/release-notes, and the bare list it
// answers when site-shell cannot draw the page. What a browser then shows, drawn by the
// real site-shell, is shell-contract/notes-page.test.mjs. What the tool's commands write to
// a real store on Cloudflare, only the first recording on pre-prod shows (README, "Releases").
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import shipped from '../flags.json' with { type: 'json' };
import V1 from './shell-contract/fixtures/release-notes-v1.0.0.json' with { type: 'json' };
import { releaseNoteBlocks } from './flags-provider.mjs';
import { ICON } from './icon.mjs';
import worker from './worker.js';

// The fixture's lines. They are this test's own and say nothing of the quiz: the app's
// notes are approved by the owner and recorded in a store, never kept in this repository.
const ADDED = 'A line recorded with a release, written for this test.';
const BEFORE = [
  'A first line from before versions, written for this test.',
  'A second one, as long as a line may be: it says nothing about the quiz and is here for its length, since the tool takes a line of up to 200 characters and a phone must still wrap it inside the page.',
  'A third, with marks a page must write as text: Q&A, "quoted" and the taker\'s own.',
];
const V1_HEADING = 'v1.0.0 \u00b7 30 December 2026';

/** An ASSETS stub that records the path it was asked for. */
function assets() {
  const seen = [];
  return { seen, fetch: async (req) => (seen.push(new URL(req.url).pathname), new Response('an asset', { headers: { 'content-type': 'text/plain' } })) };
}

/** The switch store: `values` by key, read as KV reads them. `down` makes every read fail. It refuses a write. */
function fakeStore(values = {}) {
  const store = {
    values,
    down: false,
    calls: [],
    async get(key, options) {
      store.calls.push([key, options]);
      if (store.down) throw new Error('KV GET failed: 503 Service Unavailable');
      const value = store.values[key];
      if (value === undefined) return null;
      const text = typeof value === 'string' ? value : JSON.stringify(value);
      return options?.type === 'json' ? JSON.parse(text) : text;
    },
  };
  for (const write of ['put', 'delete', 'list', 'getWithMetadata']) {
    store[write] = () => { throw new Error(`the Worker called ${write}() on the switch store; it only ever reads two keys`); };
  }
  return store;
}

/** A site-shell stand-in: records what releaseNotes() was given. `fail` makes it throw. */
function shell(fail = false) {
  const asked = [];
  return {
    asked,
    releaseNotes: async (data, opts) => {
      asked.push([structuredClone(data), structuredClone(opts)]);
      if (fail) throw new Error('fault: releaseNotes threw');
      return new Response('the page site-shell drew', { headers: { 'content-type': 'text/html; charset=utf-8', 'x-site-shell': 'test; app=quiz' } });
    },
    compose: async () => { throw new Error('the page is already composed: compose() must not be called for it'); },
  };
}

const NOTES_URL = 'https://akshayprabhakant.com/quiz/release-notes';
const get = (env, url = NOTES_URL, init) => worker.fetch(new Request(url, init), env);
/** The blocks of a bare list as `[heading, lines]` pairs, in the order written. */
const blocksIn = (html) => [...html.matchAll(/<h2>(.*?)<\/h2><ul>(.*?)<\/ul>/g)].map(([, heading, lines]) => [text(heading), [...lines.matchAll(/<li>(.*?)<\/li>/g)].map((m) => text(m[1]))]);
const text = (s) => s.replaceAll('&quot;', '"').replaceAll('&#39;', "'").replaceAll('&lt;', '<').replaceAll('&gt;', '>').replaceAll('&amp;', '&');
const BLOCKS = [[V1_HEADING, [ADDED]], ['Before v1.0.0', BEFORE]];
const pairs = (blocks) => blocks.map(({ heading, notes }) => [heading, notes]);

test('the provider file is the portfolio-app tool\'s, byte for byte, as its v9.0.0 ships it', () => {
  // skills/portfolio-app/reader/flags-provider.mjs of akshaydev17-portfolio-apps/my-skills-package
  // at the tag v9.0.0 (unchanged since v7.0.0). The file is copied and never edited here: a
  // new version of it comes with a new hash, in the change that copies it.
  const bytes = readFileSync(new URL('./flags-provider.mjs', import.meta.url));
  assert.equal(createHash('sha256').update(bytes).digest('hex'), 'd58e350f3d79e58859c1abcdcc8a45b81d98eacf06aa92e32be0b062c25f9d0a');
});

test('flags.json declares no switch: nothing in the quiz is behind one yet', () => {
  assert.deepEqual(shipped, { version: 1, flags: {}, retired: [] });
});

test('the fixture is the document the tool writes: one version\'s line, and the lines from before versions', () => {
  assert.deepEqual(V1.entries.map((e) => [e.kind, e.version, e.released, e.note]), [['change', 'v1.0.0', '2026-12-30', ADDED]]);
  assert.deepEqual(V1.before, { version: 'v1.0.0', notes: BEFORE });
  for (const line of [ADDED, ...BEFORE]) assert.ok(line.length <= 200 && !/[<>]/.test(line), 'a line the tool would take');
});

test('/quiz/release-notes: site-shell is given the tool\'s blocks, in its order, and answers the page', async () => {
  const env = { ASSETS: assets(), FLAGS: fakeStore({ 'release-notes': V1 }), SHELL: shell() };
  const res = await get(env);
  assert.equal(await res.text(), 'the page site-shell drew');
  assert.equal(res.headers.get('x-site-shell'), 'test; app=quiz');
  assert.equal(env.SHELL.asked.length, 1);
  const [data, opts] = env.SHELL.asked[0];
  // only the headings and the lines go: nothing else of the store's document
  assert.deepEqual(data, { blocks: [{ heading: V1_HEADING, notes: [ADDED] }, { heading: 'Before v1.0.0', notes: BEFORE }], updated: V1.updated });
  // no `live`: no version is marked as the running one
  assert.deepEqual(opts, { app: 'quiz', path: '/quiz/release-notes', icon: ICON });
  assert.deepEqual(env.ASSETS.seen, [], 'the export holds no such page');
  // two reads and no write: the notes, and the switch states a feature's line follows
  assert.deepEqual(env.FLAGS.calls.map(([key]) => key), ['release-notes', 'state']);
});

test('versions go highest first whatever order the store gives them, with the headings releaseNoteBlocks() words', async () => {
  const doc = { version: 1, updated: '2027-03-01T08:00:00Z', entries: [
    ['v1.9.0', '2027-02-01', 'nine'], ['v1.10.0', '2027-03-01', 'ten'], ['v1.0.0', '2026-12-30', 'one'],
  ].map(([version, date, note]) => ({ kind: 'change', version, date, released: date, note })), before: { version: 'v1.0.0', notes: ['earlier'] } };
  const env = { FLAGS: fakeStore({ 'release-notes': doc }), SHELL: shell() };
  await get(env);
  const [data] = env.SHELL.asked[0];
  assert.deepEqual(pairs(data.blocks), [['v1.10.0 \u00b7 1 March 2027', ['ten']], ['v1.9.0 \u00b7 1 February 2027', ['nine']],
    ['v1.0.0 \u00b7 30 December 2026', ['one']], ['Before v1.0.0', ['earlier']]]);
  assert.deepEqual(data.blocks.map((b) => b.heading), releaseNoteBlocks(doc).map((b) => b.heading));
});

test('a feature\'s line is not shown: this build declares no switch, so none can read as on', async () => {
  const doc = { version: 1, updated: '2027-01-20T12:00:00Z', entries: [
    { date: '2027-01-20', kind: 'feature', flag: 'some-switch', note: 'A feature turned on.', version: 'v1.1.0', released: '2027-01-20' },
    { date: '2026-12-30', kind: 'change', note: ADDED, version: 'v1.0.0', released: '2026-12-30' }], before: { version: 'v1.0.0', notes: [] } };
  const state = { version: 1, flags: { 'some-switch': { on: true } }, updated: '2027-01-20T12:00:00Z' };
  const env = { FLAGS: fakeStore({ 'release-notes': doc, state }), SHELL: shell() };
  await get(env);
  assert.deepEqual(pairs(env.SHELL.asked[0][0].blocks), [[V1_HEADING, [ADDED]]]);
});

test('nothing recorded, no store bound, or a store that cannot be read: site-shell is given no block', async (t) => {
  const errors = t.mock.method(console, 'error', () => {});
  const down = fakeStore({ 'release-notes': V1 });
  down.down = true;
  const cases = { 'an empty store': fakeStore(), 'no binding': undefined, 'a store that is down': down,
    'a store holding something else': fakeStore({ 'release-notes': 'not json at all' }) };
  const unreadable = ['a store that is down', 'a store holding something else'];
  for (const [name, FLAGS] of Object.entries(cases)) {
    errors.mock.resetCalls();
    const env = { FLAGS, SHELL: shell() };
    assert.equal((await get(env)).status, 200, name);
    assert.deepEqual(env.SHELL.asked[0][0], { blocks: [], updated: null }, name);
    const logged = errors.mock.calls.map((call) => String(call.arguments[0]));
    assert.equal(logged.length, unreadable.includes(name) ? 1 : 0, `${name}: only a store that could not be read is logged`);
    for (const line of logged) assert.match(line, /^flags: the release notes could not be read \(.+\)$/, name);
  }
});

test('site-shell unbound, without the method, or throwing: a bare list of the same notes, with no styling', async (t) => {
  const errors = t.mock.method(console, 'error', () => {});
  const cases = { unbound: undefined, 'without releaseNotes()': { compose: async () => { throw new Error('unused'); } }, throwing: shell(true) };
  for (const [name, SHELL] of Object.entries(cases)) {
    errors.mock.resetCalls();
    const res = await get({ FLAGS: fakeStore({ 'release-notes': V1 }), SHELL });
    const body = await res.text();
    assert.equal(res.status, 200, name);
    assert.equal(res.headers.get('content-type'), 'text/html; charset=utf-8', name);
    assert.equal(res.headers.get('cache-control'), 'no-store', name);
    assert.deepEqual(blocksIn(body), BLOCKS, name);
    assert.equal(body.match(/data-release-notes/g).length, 1, name);
    assert.equal(/<style|<link|style=|<script/.test(body), false, `${name}: no look of its own`);
    assert.equal(errors.mock.callCount(), SHELL ? 1 : 0, name);
  }
  const none = await (await get({ FLAGS: fakeStore() })).text();
  assert.ok(none.includes('<p class="none" data-release-notes>No release notes yet.</p>'));
});

test('every value in the bare list is written as text: a line changed outside the tool cannot put markup in the page', async () => {
  const doc = { version: 1, entries: [{ kind: 'change', version: 'v1.0.0', date: '2026-12-30', released: '2026-12-30', note: '<script>alert(1)</script> & "x"' }], updated: '<b>when</b>' };
  const body = await (await get({ FLAGS: fakeStore({ 'release-notes': doc }) })).text();
  assert.equal(body.includes('<script>'), false);
  assert.equal(body.includes('<b>'), false);
  assert.ok(body.includes('<li>&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;x&quot;</li>'));
});

test('the slash and .html forms are sent to the one address, keeping the query; no other path reads the store', async () => {
  const env = { ASSETS: assets(), FLAGS: fakeStore({ 'release-notes': V1 }), SHELL: shell() };
  for (const [url, location] of [[`${NOTES_URL}/`, '/quiz/release-notes'], [`${NOTES_URL}.html`, '/quiz/release-notes'], [`${NOTES_URL}/?x=1`, '/quiz/release-notes?x=1']]) {
    const res = await get(env, url);
    assert.deepEqual([res.status, res.headers.get('location')], [307, location], url);
  }
  for (const path of ['/quiz', '/quiz/', '/quiz/view?id=1', '/quiz/play', '/quiz/release-notes.txt', '/quiz/release-notes/x', '/quiz/release-notesx']) {
    await (await get(env, `https://akshayprabhakant.com${path}`)).text();
  }
  assert.deepEqual([env.FLAGS.calls, env.SHELL.asked], [[], []]);
  // a query does not change which page it is
  await get(env, `${NOTES_URL}?x=1`);
  assert.equal(env.SHELL.asked.length, 1);
});

test('the page is only read: GET and HEAD, anything else is refused and reads nothing', async () => {
  const env = { FLAGS: fakeStore({ 'release-notes': V1 }), SHELL: shell() };
  const res = await get(env, NOTES_URL, { method: 'POST' });
  assert.deepEqual([res.status, res.headers.get('allow')], [405, 'GET, HEAD']);
  assert.deepEqual([env.FLAGS.calls, env.SHELL.asked], [[], []]);
  assert.equal((await get(env, NOTES_URL, { method: 'HEAD' })).status, 200);
});
