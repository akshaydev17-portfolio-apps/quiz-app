// Run: node --test release-notes.test.mjs   (npm run test:worker)
//
// The release-notes page as the Worker serves it, under Node, against a stand-in for the
// switch store. The store in Cloudflare is never touched: these tests run with no account.
//
// What is read here: the tool's provider file as it was copied (its bytes are held), the
// markup release-notes.js makes of the blocks, and worker.js writing it into the page for
// /quiz/release-notes and for no other path. What a browser then shows is
// shell-contract/notes-page.test.mjs. What the tool's commands write to a real store on
// Cloudflare, only the first recording on pre-prod shows (README, "Releases").
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import shipped from '../flags.json' with { type: 'json' };
import V1 from './shell-contract/fixtures/release-notes-v1.0.0.json' with { type: 'json' };
import { releaseNoteBlocks } from './flags-provider.mjs';
import { NO_NOTES, notesHtml, withNotes } from './release-notes.js';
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

const BUILT = `<!DOCTYPE html><html><head><meta charSet="utf-8"/></head><body><h2>Release notes</h2><div class="relnotes" data-notes-slot="">${NO_NOTES}</div></body></html>`;
const built = () => new Response(BUILT, { headers: { 'content-type': 'text/html; charset=utf-8', etag: '"notes"', 'last-modified': 'Wed, 30 Dec 2026 00:00:00 GMT', 'content-length': String(BUILT.length) } });

/** An ASSETS stub that records the path it was asked for and answers with `respond`. */
function assets(respond = built) {
  const seen = [];
  return { seen, fetch: async (req) => (seen.push(new URL(req.url).pathname), respond()) };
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

const NOTES_URL = 'https://akshayprabhakant.com/quiz/release-notes';
const get = (env, url = NOTES_URL) => worker.fetch(new Request(url), env);
/** The blocks in served markup as `[heading, lines]` pairs, in the order written. */
const blocksIn = (html) => [...html.matchAll(/<li><h3>(.*?)<\/h3><ul>(.*?)<\/ul><\/li>/g)].map(([, heading, lines]) => [heading, [...lines.matchAll(/<li>(.*?)<\/li>/g)].map((m) => m[1])]);
const text = (s) => s.replaceAll('&amp;', '&').replaceAll('&quot;', '"').replaceAll('&#39;', "'").replaceAll('&lt;', '<').replaceAll('&gt;', '>');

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

test('the markup is the tool\'s blocks, in its order, each its heading and then its lines; nothing is worded here', async () => {
  const notes = { entries: [{ version: 'v1.0.0', date: '2026-12-30', note: ADDED }], before: V1.before, updated: V1.updated };
  const html = notesHtml(notes);
  assert.deepEqual(blocksIn(html).map(([heading, lines]) => [text(heading), lines.map(text)]), [[V1_HEADING, [ADDED]], ['Before v1.0.0', BEFORE]]);
  assert.deepEqual(blocksIn(html).map(([heading]) => text(heading)), releaseNoteBlocks(notes).map((b) => b.heading), 'the headings are releaseNoteBlocks\' own');
  assert.match(html, /^<ol class="notes" data-release-notes>\n/);
  assert.match(html, /<p class="asof">Last updated <time datetime="2026-12-30">30 December 2026<\/time>\.<\/p>$/);
});

test('versions come highest first whatever order the store gives them, and the block from before versions is last', () => {
  const notes = { entries: [
    { version: 'v1.9.0', date: '2027-02-01', note: 'nine' }, { version: 'v1.10.0', date: '2027-03-01', note: 'ten' },
    { version: 'v1.0.0', date: '2026-12-30', note: 'one' }, { version: 'v1.10.0', date: '2027-03-01', note: 'ten again' },
  ], before: { version: 'v1.0.0', notes: ['earlier'] }, updated: '2027-03-01T08:00:00Z' };
  assert.deepEqual(blocksIn(notesHtml(notes)), [
    ['v1.10.0 \u00b7 1 March 2027', ['ten', 'ten again']], ['v1.9.0 \u00b7 1 February 2027', ['nine']],
    ['v1.0.0 \u00b7 30 December 2026', ['one']], ['Before v1.0.0', ['earlier']]]);
});

test('a store that has recorded no version yet gives one block for each day, newest first', () => {
  const notes = { entries: [{ date: '2026-12-29', note: 'older' }, { date: '2026-12-30', note: 'newer' }], updated: '2026-12-30T09:00:00Z' };
  assert.deepEqual(blocksIn(notesHtml(notes)), [['30 December 2026', ['newer']], ['29 December 2026', ['older']]]);
});

test('every value is written as text: a line changed outside the tool cannot put markup in the page', () => {
  const html = notesHtml({ entries: [{ version: 'v1.0.0', date: '2026-12-30', note: '<script>alert(1)</script> & "x"' }], updated: '<b>when</b>' });
  assert.equal(html.includes('<script>'), false);
  assert.ok(html.includes('<li>&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;x&quot;</li>'));
  assert.equal(html.includes('<b>'), false, 'an `updated` that is not a time is not shown at all');
  assert.equal(html.includes('asof'), false);
});

test('with no notes the page is exactly as built; with notes they stand where the line was, once', () => {
  for (const none of [null, undefined, {}, { entries: [], updated: null }, { entries: [{ note: '', date: '2026-12-30' }] }]) {
    assert.equal(notesHtml(none), '');
    assert.equal(withNotes(BUILT, none), BUILT);
  }
  const page = withNotes(BUILT, { entries: [{ version: 'v1.0.0', date: '2026-12-30', note: 'one' }], updated: '2026-12-30T09:00:00Z' });
  assert.equal(page.includes(NO_NOTES), false);
  assert.equal(page.match(/data-release-notes/g).length, 1);
  assert.ok(page.includes('<div class="relnotes" data-notes-slot=""><ol class="notes" data-release-notes>'), 'inside the page\'s place for them');
  // a page with no place for the notes is served as it is
  assert.equal(withNotes('<html><body>other</body></html>', { entries: [{ version: 'v1.0.0', date: '2026-12-30', note: 'one' }] }), '<html><body>other</body></html>');
  // and a line holding `$&` is written as it is, not as a replacement pattern
  assert.ok(withNotes(BUILT, { entries: [{ date: '2026-12-30', note: 'costs $& more' }] }).includes('<li>costs $&amp; more</li>'));
});

test('/quiz/release-notes: the Worker writes this store\'s notes into the page, and nothing else of the store', async () => {
  const env = { ASSETS: assets(), FLAGS: fakeStore({ 'release-notes': V1 }) };
  const res = await get(env);
  const body = await res.text();
  assert.equal(res.status, 200);
  assert.deepEqual(env.ASSETS.seen, ['/release-notes']);
  assert.deepEqual(blocksIn(body).map(([heading, lines]) => [text(heading), lines.map(text)]), [[V1_HEADING, [ADDED]], ['Before v1.0.0', BEFORE]]);
  assert.equal(body.includes(NO_NOTES), false);
  assert.ok(body.includes('Last updated <time datetime="2026-12-30">30 December 2026</time>.'));
  // what the document holds beside the lines stays in the store: the commit, and the log entries v9.0.0 names
  for (const kept of [V1.entries[0].commit, V1.entry, V1.after, 'change']) assert.equal(body.includes(kept), false, kept);
  // the notes change without a deploy, so the answer carries no validator of the file's
  for (const name of ['etag', 'last-modified', 'content-length']) assert.equal(res.headers.get(name), null, name);
  assert.equal(res.headers.get('content-type'), 'text/html; charset=utf-8');
  // two reads and no write: the notes, and the switch states a feature's line follows
  assert.deepEqual(env.FLAGS.calls.map(([key]) => key), ['release-notes', 'state']);
});

test('a feature\'s line is not shown: this build declares no switch, so none can read as on', async () => {
  const doc = { version: 1, updated: '2027-01-20T12:00:00Z', entries: [
    { date: '2027-01-20', kind: 'feature', flag: 'some-switch', note: 'A feature turned on.', version: 'v1.1.0', released: '2027-01-20' },
    { date: '2026-12-30', kind: 'change', note: ADDED, version: 'v1.0.0', released: '2026-12-30' }], before: { version: 'v1.0.0', notes: [] } };
  const state = { version: 1, flags: { 'some-switch': { on: true } }, updated: '2027-01-20T12:00:00Z' };
  const body = await (await get({ ASSETS: assets(), FLAGS: fakeStore({ 'release-notes': doc, state }) })).text();
  assert.deepEqual(blocksIn(body), [[V1_HEADING, [ADDED]]]);
  assert.equal(body.includes('some-switch'), false);
  assert.equal(body.includes('A feature turned on.'), false);
});

test('nothing recorded, no store bound, or a store that cannot be read: the page is served as built', async (t) => {
  const errors = t.mock.method(console, 'error', () => {});
  const down = fakeStore({ 'release-notes': V1 });
  down.down = true;
  const cases = { 'an empty store': fakeStore(), 'no binding': undefined, 'a store that is down': down,
    'a store holding something else': fakeStore({ 'release-notes': 'not json at all' }) };
  const unreadable = ['a store that is down', 'a store holding something else'];
  for (const [name, FLAGS] of Object.entries(cases)) {
    errors.mock.resetCalls();
    const res = await get({ ASSETS: assets(), FLAGS });
    assert.equal(res.status, 200, name);
    assert.equal(await res.text(), BUILT, name);
    const logged = errors.mock.calls.map((call) => String(call.arguments[0]));
    assert.equal(logged.length, unreadable.includes(name) ? 1 : 0, `${name}: only a store that could not be read is logged`);
    for (const line of logged) assert.match(line, /^flags: the release notes could not be read \(.+\)$/, name);
    assert.equal(res.headers.get('etag'), null, `${name}: still no validator, so the notes show as soon as they exist`);
  }
});

test('the notes go through site-shell like every page, and its fallback fetches them again', async (t) => {
  const composed = [];
  const SHELL = { compose: async (res, opts) => (composed.push(opts), new Response(`shell:${await res.text()}`, { headers: { 'content-type': 'text/html', 'x-site-shell': 'test; app=quiz' } })) };
  const env = { ASSETS: assets(), FLAGS: fakeStore({ 'release-notes': V1 }), SHELL };
  const body = await (await get(env)).text();
  assert.ok(body.startsWith('shell:<!DOCTYPE html>'));
  assert.deepEqual(blocksIn(body).map(([heading]) => text(heading)), [V1_HEADING, 'Before v1.0.0']);
  assert.deepEqual(composed, [{ app: 'quiz', assetBase: '/quiz/_site/' }]);

  t.mock.method(console, 'error', () => {});
  const failing = { ASSETS: assets(), FLAGS: fakeStore({ 'release-notes': V1 }), SHELL: { compose: async (res) => { await res.text(); throw new Error('fault: compose threw'); } } };
  const fallback = await get(failing);
  assert.deepEqual(blocksIn(await fallback.text()).map(([heading]) => text(heading)), [V1_HEADING, 'Before v1.0.0'], 'the page as built, with its notes');
  assert.deepEqual(failing.ASSETS.seen, ['/release-notes', '/release-notes']);
  assert.equal(fallback.headers.get('x-site-shell'), null);
});

test('only the page\'s own path reads the store; its slash form and every other page do not', async () => {
  const redirect = () => new Response(null, { status: 307, headers: { location: '/release-notes' } });
  const env = { ASSETS: assets(redirect), FLAGS: fakeStore({ 'release-notes': V1 }) };
  // the asset layer sends the slash form to the bare one; the Worker re-prefixes it and reads nothing
  const slash = await get(env, `${NOTES_URL}/`);
  assert.equal(slash.status, 307);
  assert.equal(slash.headers.get('location'), '/quiz/release-notes');
  assert.deepEqual(env.ASSETS.seen, ['/release-notes/']);

  const others = { ASSETS: assets(), FLAGS: fakeStore({ 'release-notes': V1 }) };
  for (const path of ['/quiz', '/quiz/', '/quiz/view?id=1', '/quiz/play', '/quiz/release-notes.txt', '/quiz/release-notes/x', '/quiz/release-notesx']) {
    assert.equal(await (await get(others, `https://akshayprabhakant.com${path}`)).text(), BUILT, path);
  }
  assert.deepEqual([env.FLAGS.calls, others.FLAGS.calls], [[], []]);
  // a query does not change which page it is
  const query = { ASSETS: assets(), FLAGS: fakeStore({ 'release-notes': V1 }) };
  assert.equal(blocksIn(await (await get(query, `${NOTES_URL}?x=1`)).text()).length, 2);
});

test('an answer that is not the page (a 404, a redirect, another type) is passed on unread', async () => {
  for (const respond of [() => new Response('nope', { status: 404, headers: { 'content-type': 'text/html' } }),
    () => new Response('{}', { headers: { 'content-type': 'application/json' } })]) {
    const env = { ASSETS: assets(respond), FLAGS: fakeStore({ 'release-notes': V1 }) };
    const res = await get(env);
    assert.equal(await res.text(), await respond().text());
    assert.deepEqual(env.FLAGS.calls, []);
  }
});
