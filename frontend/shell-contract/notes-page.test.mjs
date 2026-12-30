// The release-notes page as a reader sees it, in a browser: the frontend Worker in local
// workerd with the real site-shell behind it (harness.mjs, no Cloudflare account), its FLAGS
// binding a local key-value store this test fills, and headless Chrome reading the page
// site-shell draws.
//
// The template is site-themes' (README "Release notes"), and this repository's CI checks it
// out at its main: so only the content is read here (the headings and lines, their order,
// nothing past the edge), never its layout, type or colours. Those are tested there. It needs what the other shell tests need:
//
//   SITE_THEMES_DIR=/path/to/site-themes npm run test:notes
//
// The store is filled with fixtures/release-notes-v1.0.0.json: the document the
// portfolio-app tool at v9.0.0 wrote under "release-notes" when these two commands were
// run, in this order, against the stand-in stores of its own test suite:
//
//   flags before-notes --env preprod --note "<each of the three lines>"
//   flags release --env preprod --sha <commit> --version v1.0.0 --note "<the one line>"
//
// The lines are this test's own and say nothing of the quiz: the app's notes are approved
// by the owner and recorded in a store, never kept in this repository. So what is read here
// is the path from the store to the screen: the provider, what the Worker hands site-shell,
// and the page it draws; and the bare list when site-shell cannot. The
// headings are the tool's (releaseNoteBlocks in flags-provider.mjs). What the commands write
// to a real store on Cloudflare, and what a deployed Worker reads from it, only the first
// recording on pre-prod shows (README, "Releases").
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, before, test } from 'node:test';
import { chromium } from 'playwright-core';
import { APP, PREPROD, SHELL, THROWING_SHELL, UNBOUND, session, storeLocally } from './harness.mjs';

const NOTES = '/quiz/release-notes';
const V1 = JSON.parse(readFileSync(new URL('./fixtures/release-notes-v1.0.0.json', import.meta.url), 'utf8'));
const ADDED = 'A line recorded with a release, written for this test.';
const BEFORE = [
  'A first line from before versions, written for this test.',
  'A second one, as long as a line may be: it says nothing about the quiz and is here for its length, since the tool takes a line of up to 200 characters and a phone must still wrap it inside the page.',
  'A third, with marks a page must write as text: Q&A, "quoted" and the taker\'s own.',
];
/** The headings and lines of V1 in the order a reader meets them; a version's day follows it. */
const V1_SAID = ['v1.0.0', '30 December 2026', ADDED, 'Before v1.0.0', ...BEFORE];
const NONE = 'No release notes yet.';
const DESKTOP = { viewport: { width: 1280, height: 900 } };
const PHONES = [360, 390, 412].map((width) => ({ viewport: { width, height: 800 }, isMobile: true, hasTouch: true, deviceScaleFactor: 3 }));

let browser;
before(async () => {
  browser = await chromium.launch({ channel: 'chrome' });
});
after(() => browser?.close());

/**
 * Opens `path` as one visitor. Returns the page, the paths it asked for and whatever went
 * wrong on the way.
 */
async function open(base, path, { device = DESKTOP } = {}) {
  const context = await browser.newContext(device);
  const page = await context.newPage();
  const problems = [];
  const asked = [];
  page.on('pageerror', (err) => problems.push(`uncaught: ${err.message}`));
  page.on('console', (msg) => {
    if (msg.type() === 'error') problems.push(`console.error: ${msg.text()}`);
  });
  page.on('request', (r) => asked.push(new URL(r.url()).pathname));
  page.on('response', (r) => {
    if (r.status() >= 400 && r.url().startsWith(base)) problems.push(`${r.status()}: ${r.url()}`);
  });
  const response = await page.goto(`${base}${path}`, { waitUntil: 'load' });
  return { page, response, problems, asked, close: () => context.close() };
}

/** What the notes page shows. */
function read(page) {
  return page.evaluate(() => {
    const places = [...document.querySelectorAll('[data-release-notes]')];
    const past = [...document.querySelectorAll('[data-release-notes], [data-release-notes] *')]
      .filter((el) => el.getBoundingClientRect().right > innerWidth + 0.5).length;
    return {
      places: places.length,
      said: places[0]?.textContent ?? '',
      lines: [...document.querySelectorAll('[data-release-notes] li')].map((li) => li.textContent),
      title: document.title,
      h1: [...document.querySelectorAll('h1')].map((h) => h.textContent),
      trail: [...document.querySelectorAll('nav.sp-trail li')].map((li) => li.textContent),
      home: document.querySelectorAll('a[href="/quiz"]').length,
      text: document.body.innerText,
      ribbon: getComputedStyle(document.documentElement, '::before').content.includes('PRE-PROD'),
      pastTheEdge: past,
      scrollWidth: document.documentElement.scrollWidth, innerWidth,
    };
  });
}

/** `said` holds every one of `wanted`, in that order. */
function inOrder(said, wanted, at = '') {
  let from = 0;
  for (const part of wanted) {
    const found = said.indexOf(part, from);
    assert.ok(found >= 0, `${at} missing, or out of order: ${part}`);
    from = found + part.length;
  }
}

// First, before any test writes a store: every session of this run shares one local state.
test('nothing recorded in either store, as right after a deploy: pre-prod\'s page and the live one both say there are no notes yet', async (t) => {
  for (const [name, extra] of [['live', []], ['pre-prod', PREPROD]]) {
    const s = await session(t, [APP, SHELL], extra);
    const { page, problems, close } = await open(s.base, NOTES);
    const seen = await read(page);
    await close();
    assert.deepEqual(problems, [], name);
    assert.deepEqual([seen.places, seen.said, seen.lines], [1, NONE, []], name);
    assert.equal(seen.ribbon, name === 'pre-prod', `${name}: composed by its own site-shell`);
    assert.deepEqual([seen.title, seen.h1], ['Release notes: Quiz Room', ['Release notes']], name);
    assert.deepEqual(seen.trail, ['Quiz Room', 'Release notes'], `${name}: its place in the site path`);
  }
});

test('the lines from before versions, recorded on pre-prod while no version is: the page still says there are no notes yet', async (t) => {
  // what `flags before-notes` alone leaves under "release-notes": the lines wait in the tool's
  // release record, which no page reads, until the first release recorded with a version
  storeLocally({ 'release-notes': { version: 1, updated: '2026-12-30T09:00:00Z', entries: [] } }, PREPROD);
  const s = await session(t, [APP, SHELL], PREPROD);
  const { page, problems, close } = await open(s.base, NOTES);
  const seen = await read(page);
  await close();
  assert.deepEqual(problems, []);
  assert.deepEqual([seen.places, seen.said], [1, NONE]);
  for (const line of BEFORE) assert.equal(seen.text.includes(line), false, line);
});

test('pre-prod\'s store holds v1.0.0 and the lines from before versions: its page shows both, each line as recorded; the live page shows none of it', async (t) => {
  storeLocally({ 'release-notes': V1 }, PREPROD);
  const preprod = await session(t, [APP, SHELL], PREPROD);
  const live = await session(t, [APP, SHELL]);

  const { page, problems, asked, close } = await open(preprod.base, NOTES);
  const seen = await read(page);
  await close();
  assert.deepEqual(problems, [], 'no console error or failed request');
  assert.equal(seen.ribbon, true, 'this is the twin');
  inOrder(seen.said, V1_SAID);
  assert.deepEqual(seen.lines, [ADDED, ...BEFORE], 'each line exactly as recorded');
  assert.equal(seen.places, 1);
  assert.equal(seen.text.includes(NONE), false);
  for (const kept of [V1.entries[0].commit, V1.entry, V1.after]) assert.equal(seen.text.includes(kept), false, 'nothing of the document but its lines');
  // signed in or not, the page is the same and asks the API nothing (docs/adr/0038)
  assert.deepEqual(asked.filter((p) => p.startsWith('/quiz/api/')), []);
  assert.ok(seen.home >= 1, 'and there is a way back to the quizzes');

  // the live Worker reads its own store, which holds nothing
  const other = await open(live.base, NOTES);
  const onLive = await read(other.page);
  await other.close();
  assert.deepEqual(other.problems, []);
  assert.deepEqual([onLive.ribbon, onLive.places, onLive.said], [false, 1, NONE]);
  for (const line of [ADDED, ...BEFORE, 'v1.0.0']) assert.equal(onLive.text.includes(line), false, `the live page: ${line}`);
});

test('the longest heading a version can have, and a line that is one unbroken word, stay inside the page', async (t) => {
  const word = 'x'.repeat(200);
  storeLocally({ 'release-notes': { version: 1, updated: '2027-09-30T09:00:00Z',
    entries: [{ date: '2027-09-30', kind: 'change', note: word, version: 'v10.20.30', released: '2027-09-30' }], before: { version: 'v10.20.30', notes: [] } } }, PREPROD);
  const s = await session(t, [APP, SHELL], PREPROD);
  for (const device of [DESKTOP, ...PHONES]) {
    const { page, close } = await open(s.base, NOTES, { device });
    const seen = await read(page);
    await close();
    const at = `${device.viewport.width} px`;
    inOrder(seen.said, ['v10.20.30', '30 September 2027', word], at);
    assert.equal(seen.pastTheEdge, 0, at);
    assert.deepEqual([seen.scrollWidth, seen.innerWidth], [device.viewport.width, device.viewport.width], at);
  }
});

test('site-shell unbound, or unable to draw the page: the same notes as a bare list', async (t) => {
  storeLocally({ 'release-notes': V1 });
  for (const [name, configs] of [['unbound', [UNBOUND]], ['throwing', [APP, THROWING_SHELL]]]) {
    const s = await session(t, configs);
    const res = await fetch(`${s.base}${NOTES}`);
    const body = await res.text();
    assert.equal(res.status, 200, name);
    assert.equal(res.headers.get('x-site-shell'), null, name);
    assert.equal(body.split('data-release-notes').length - 1, 1, name);
    inOrder(body, ['v1.0.0', ADDED, 'Before v1.0.0', BEFORE[0]], name);
  }
});

test('the page has one address: its slash form and its .html form are sent to /quiz/release-notes, and nothing below it is a page', async (t) => {
  storeLocally({ 'release-notes': V1 }, PREPROD);
  const s = await session(t, [APP, SHELL], PREPROD);
  const ask = (path) => fetch(`${s.base}${path}`, { redirect: 'manual' });
  for (const form of [`${NOTES}/`, `${NOTES}.html`]) {
    const res = await ask(form);
    assert.deepEqual([res.status, res.headers.get('location')], [307, NOTES], form);
  }
  // a query is kept by the redirect, and does not change which page it is
  assert.equal((await ask(`${NOTES}/?x=1`)).headers.get('location'), `${NOTES}?x=1`);
  const bare = await ask(NOTES);
  assert.equal(bare.status, 200);
  assert.match(bare.headers.get('x-site-shell') ?? '', /; app=quiz$/);
  assert.equal((await bare.text()).split('data-release-notes').length - 1, 1);
  const below = await ask(`${NOTES}/v1.0.0`);
  assert.equal(below.status, 404);
  assert.equal((await below.text()).includes('data-release-notes'), false);
});

test('the quiz home links the page at its foot, with a plain link: following it loads the page, with its notes', async (t) => {
  storeLocally({ 'release-notes': V1 }, PREPROD);
  const s = await session(t, [APP, SHELL], PREPROD);
  const { page, asked, close } = await open(s.base, '/quiz');
  const link = page.locator('footer.pagefoot a', { hasText: 'Release notes' });
  assert.equal(await link.getAttribute('href'), NOTES);
  const height = await link.evaluate((el) => el.getBoundingClientRect().height);
  assert.ok(height >= 44, `the link is 44 px to tap (${height})`);
  const [response] = await Promise.all([page.waitForNavigation({ waitUntil: 'load' }), link.click()]);
  assert.match(response.headers()['x-site-shell'] ?? '', /; app=quiz$/, 'a page load, composed, not a client-side move');
  inOrder((await read(page)).said, V1_SAID);
  await close();
  // Signed out on the live host only the page itself is open to the visitor (docs/adr/0038):
  // no page data of it is asked for, before the click or after.
  assert.deepEqual(asked.filter((p) => p.startsWith(`${NOTES}.`)), [], 'no /quiz/release-notes.txt');
});

test('once live has recorded the release, the live page shows live\'s own blocks, with live\'s own day; pre-prod keeps its own', async (t) => {
  // live recorded v1.0.0 three days after the preview on pre-prod: the same lines, its own day
  const LIVE = { ...V1, updated: '2027-01-02T10:00:00Z', entries: V1.entries.map((entry) => ({ ...entry, date: '2027-01-02', released: '2027-01-02' })) };
  storeLocally({ 'release-notes': LIVE });
  storeLocally({ 'release-notes': V1 }, PREPROD);
  const live = await open((await session(t, [APP, SHELL])).base, NOTES);
  const onLive = await read(live.page);
  await live.close();
  assert.deepEqual(live.problems, []);
  assert.equal(onLive.ribbon, false);
  inOrder(onLive.said, ['v1.0.0', '2 January 2027', ADDED, 'Before v1.0.0', ...BEFORE]);
  assert.equal(onLive.text.includes('30 December 2026'), false, 'nothing of pre-prod\'s record');
  const preprod = await open((await session(t, [APP, SHELL], PREPROD)).base, NOTES);
  const onPreprod = await read(preprod.page);
  await preprod.close();
  inOrder(onPreprod.said, V1_SAID);
  assert.equal(onPreprod.text.includes('2 January 2027'), false, 'nothing of live\'s record');
});
