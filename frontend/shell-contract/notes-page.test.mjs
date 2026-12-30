// The release-notes page as a reader sees it, in a browser: the frontend Worker in local
// workerd behind the real site-shell (harness.mjs, no Cloudflare account), its FLAGS binding
// a local key-value store this test fills, and headless Chrome reading the page after React
// has taken it over. It needs what the other shell tests need:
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
// is the path from the store to the screen: the provider, the Worker's markup, site-shell,
// the page's stylesheet, and React leaving the notes where the Worker put them. The
// headings are the tool's (releaseNoteBlocks in flags-provider.mjs). What the commands write
// to a real store on Cloudflare, and what a deployed Worker reads from it, only the first
// recording on pre-prod shows (README, "Releases").
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, before, test } from 'node:test';
import { chromium } from 'playwright-core';
import { APP, PREPROD, SHELL, session, storeLocally } from './harness.mjs';

const NOTES = '/quiz/release-notes';
const V1 = JSON.parse(readFileSync(new URL('./fixtures/release-notes-v1.0.0.json', import.meta.url), 'utf8'));
const ADDED = 'A line recorded with a release, written for this test.';
const BEFORE = [
  'A first line from before versions, written for this test.',
  'A second one, as long as a line may be: it says nothing about the quiz and is here for its length, since the tool takes a line of up to 200 characters and a phone must still wrap it inside the page.',
  'A third, with marks a page must write as text: Q&A, "quoted" and the taker\'s own.',
];
const V1_BLOCKS = [['v1.0.0 \u00b7 30 December 2026', [ADDED]], ['Before v1.0.0', BEFORE]];
const NONE = 'No release notes yet.';
const DESKTOP = { viewport: { width: 1280, height: 900 } };
const PHONES = [360, 390, 412].map((width) => ({ viewport: { width, height: 800 }, isMobile: true, hasTouch: true, deviceScaleFactor: 3 }));
/** A signed-in reader, and Access's answer to a visitor with no session: a redirect to its login. */
const ME = { email: 'reader@example.com', display_name: 'Reader', role: 'solver' };
const SIGNED_OUT = { status: 302, headers: { location: 'https://team.cloudflareaccess.com/cdn-cgi/access/login/akshayprabhakant.com' } };

let browser;
before(async () => {
  browser = await chromium.launch({ channel: 'chrome' });
});
after(() => browser?.close());

/**
 * Opens `path` as one visitor and waits until React has taken the page over and the
 * masthead shows who is reading, so what is read afterwards is what stays on the screen.
 * The quiz API is not part of this session: /me answers as `signedIn` says, and every other
 * call is held open. So are Next's prefetches of other pages' data (`?_rsc=`), as in
 * hydration.test.mjs, but for the pages in `navigableTo`, which a client-side move to them
 * needs. Returns the page and whatever went wrong on the way.
 */
async function open(base, path, { device = DESKTOP, signedIn = true, navigableTo = [] } = {}) {
  const context = await browser.newContext(device);
  const page = await context.newPage();
  const problems = [];
  page.on('pageerror', (err) => problems.push(`uncaught: ${err.message}`));
  page.on('console', (msg) => {
    if (msg.type() === 'error' || /hydrat/i.test(msg.text())) problems.push(`console.${msg.type()}: ${msg.text()}`);
  });
  page.on('response', (r) => {
    if (r.status() >= 400 && r.url().startsWith(base)) problems.push(`${r.status()}: ${r.url()}`);
  });
  await page.route((url) => url.pathname.startsWith('/quiz/api/') || (url.searchParams.has('_rsc') && !navigableTo.some((p) => url.pathname.startsWith(`${p}.`))), (route) => {
    if (new URL(route.request().url()).pathname !== '/quiz/api/me') return undefined; // held open
    return signedIn ? route.fulfill({ json: ME }) : route.fulfill(SIGNED_OUT);
  });
  await page.goto(`${base}${path}`, { waitUntil: 'load' });
  await page.waitForFunction(() => Object.keys(document.body).some((k) => k.startsWith('__reactFiber$')));
  await settled(page, signedIn);
  return { page, problems, close: () => context.close() };
}

/** Waits for the masthead to say who is reading: the last render the page makes by itself. */
async function settled(page, signedIn = true) {
  await page.waitForFunction((want) => [...document.querySelectorAll('header.masthead .who .linkbtn')].some((el) => el.textContent === want),
    signedIn ? 'Sign out' : 'Sign in', { timeout: 10_000 });
  await page.waitForTimeout(300);
}

/** What the notes page shows, read from the screen. */
function read(page) {
  return page.evaluate(() => {
    const box = (el) => { const r = el.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width }; };
    // how many lines of the screen a text takes: one box for each
    const rows = (el) => { const range = document.createRange(); range.selectNodeContents(el); return new Set([...range.getClientRects()].map((r) => Math.round(r.top))).size; };
    const shown = (el) => { const cs = getComputedStyle(el); const r = el.getBoundingClientRect(); return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
    return {
      places: document.querySelectorAll('.relnotes [data-release-notes]').length,
      none: document.querySelector('.relnotes p.none')?.textContent ?? null,
      blocks: [...document.querySelectorAll('.relnotes ol.notes > li')].map((li) => {
        const heading = li.querySelector(':scope > h3');
        const lines = [...li.querySelectorAll(':scope > ul > li')];
        return {
          heading: heading?.textContent ?? null, headingRows: heading ? rows(heading) : 0, headingBox: heading && box(heading),
          lines: lines.map((line) => line.textContent), linesBox: box(li.querySelector(':scope > ul')),
          allShown: !!heading && shown(heading) && lines.every(shown),
          pastTheEdge: [heading, ...lines].filter((el) => el && el.getBoundingClientRect().right > innerWidth + 0.5).length,
        };
      }),
      asOf: document.querySelector('.relnotes p.asof')?.textContent ?? null,
      headings: [...document.querySelectorAll('.frame h1, .frame h2, .frame h3')].map((h) => `${h.tagName} ${h.textContent}`),
      trail: [...document.querySelectorAll('header.masthead nav.sp-trail li')].map((li) => li.textContent),
      who: [...document.querySelectorAll('header.masthead .who .linkbtn')].map((el) => el.textContent),
      back: document.querySelector('.view-foot a.btn')?.getAttribute('href') ?? null,
      text: document.body.innerText,
      ribbon: getComputedStyle(document.documentElement, '::before').content.includes('PRE-PROD'),
      scrollWidth: document.documentElement.scrollWidth, innerWidth,
    };
  });
}

/** The blocks as `[heading, lines]` pairs: what a reader reads, top to bottom. */
const said = (seen) => seen.blocks.map((b) => [b.heading, b.lines]);

// First, before any test writes a store: every session of this run shares one local state.
test('nothing recorded in either store, as right after a deploy: pre-prod\'s page and the live one both say there are no notes yet', async (t) => {
  for (const [name, extra] of [['live', []], ['pre-prod', PREPROD]]) {
    const s = await session(t, [APP, SHELL], extra);
    const { page, problems, close } = await open(s.base, NOTES);
    const seen = await read(page);
    await close();
    assert.deepEqual(problems, [], name);
    assert.deepEqual([seen.places, seen.none, seen.blocks.length, seen.asOf], [1, NONE, 0, null], name);
    assert.equal(seen.ribbon, name === 'pre-prod', `${name}: composed by its own site-shell`);
    assert.deepEqual(seen.headings, ['H2 Release notes'], name);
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
  assert.deepEqual([seen.places, seen.none, seen.blocks.length], [1, NONE, 0]);
  for (const line of BEFORE) assert.equal(seen.text.includes(line), false, line);
});

test('pre-prod\'s store holds v1.0.0 and the lines from before versions: its page shows the two blocks, headed "v1.0.0 · 30 December 2026" and "Before v1.0.0", after React has taken the page over; the live page shows none of it', async (t) => {
  storeLocally({ 'release-notes': V1 }, PREPROD);
  const preprod = await session(t, [APP, SHELL], PREPROD);
  const live = await session(t, [APP, SHELL]);

  const { page, problems, close } = await open(preprod.base, NOTES);
  const seen = await read(page);
  await close();
  assert.deepEqual(problems, [], 'no hydration warning, console error or failed request');
  assert.equal(seen.ribbon, true, 'this is the twin');
  assert.deepEqual(said(seen), V1_BLOCKS, 'two blocks, in this order, each line exactly as recorded');
  assert.deepEqual([seen.places, seen.none], [1, null], 'the notes stand where the line was');
  assert.equal(seen.text.includes(NONE), false);
  assert.equal(seen.asOf, 'Last updated 30 December 2026.');
  // the page's outline: its title, then one heading for each block
  assert.deepEqual(seen.headings, ['H2 Release notes', 'H3 v1.0.0 \u00b7 30 December 2026', 'H3 Before v1.0.0']);
  for (const kept of [V1.entries[0].commit, V1.entry, V1.after]) assert.equal(seen.text.includes(kept), false, 'nothing of the document but its lines');
  const [version, earlier] = seen.blocks;
  for (const [name, block] of [['v1.0.0', version], ['Before v1.0.0', earlier]]) {
    assert.ok(block.allShown, `${name}: its heading and every line are drawn`);
    assert.equal(block.headingRows, 1, `${name}: the heading is one line on a wide screen`);
    assert.ok(block.headingBox.right <= block.linesBox.left, `${name}: the heading stands beside its lines`);
    assert.equal(block.pastTheEdge, 0, name);
  }
  assert.ok(version.linesBox.bottom <= earlier.headingBox.top, 'the version is above what came before it');
  assert.equal(version.headingBox.left, earlier.headingBox.left, 'the headings share a column');
  assert.equal(version.linesBox.left, earlier.linesBox.left, 'and so do the lines');
  assert.deepEqual([seen.scrollWidth, seen.innerWidth], [1280, 1280]);

  // the live Worker reads its own store, which holds nothing
  const other = await open(live.base, NOTES);
  const onLive = await read(other.page);
  await other.close();
  assert.deepEqual(other.problems, []);
  assert.deepEqual([onLive.ribbon, onLive.places, onLive.none, onLive.blocks.length, onLive.asOf], [false, 1, NONE, 0, null]);
  for (const line of [ADDED, ...BEFORE, 'v1.0.0']) assert.equal(onLive.text.includes(line), false, `the live page: ${line}`);
});

test('a visitor who is not signed in reads the same notes, under a masthead that offers Sign in', async (t) => {
  storeLocally({ 'release-notes': V1 }, PREPROD);
  const s = await session(t, [APP, SHELL], PREPROD);
  const { page, problems, close } = await open(s.base, NOTES, { signedIn: false });
  const seen = await read(page);
  await close();
  // The one "problem" is the browser's own line for the redirect it was told not to follow.
  assert.deepEqual(problems.filter((p) => !/api\/me/.test(p)), []);
  assert.deepEqual(said(seen), V1_BLOCKS);
  assert.deepEqual(seen.who, ['Sign in'], 'no History, no Sign out');
  assert.equal(seen.back, '/quiz', 'and the way back to the quizzes');
});

test('on a phone the two blocks are laid out to the screen\'s width: each heading above its lines, nothing past the edge', async (t) => {
  storeLocally({ 'release-notes': V1 }, PREPROD);
  const s = await session(t, [APP, SHELL], PREPROD);
  for (const device of PHONES) {
    const { page, problems, close } = await open(s.base, NOTES, { device });
    const seen = await read(page);
    await close();
    const at = `${device.viewport.width} px`;
    assert.deepEqual(problems, [], at);
    assert.deepEqual(said(seen), V1_BLOCKS, at);
    assert.deepEqual([seen.scrollWidth, seen.innerWidth], [device.viewport.width, device.viewport.width], `${at}: the page lays out at the screen's width`);
    for (const block of seen.blocks) {
      assert.ok(block.allShown, `${at}: ${block.heading}`);
      assert.ok(block.headingBox.bottom <= block.linesBox.top, `${at}: ${block.heading} stands above its lines`);
      assert.equal(block.headingRows, 1, `${at}: ${block.heading} is one line`);
      assert.equal(block.pastTheEdge, 0, `${at}: ${block.heading}`);
      assert.ok(block.linesBox.width > device.viewport.width * 0.8, `${at}: the lines take the width of the screen`);
    }
  }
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
    assert.deepEqual(said(seen), [['v10.20.30 \u00b7 30 September 2027', [word]]], at);
    assert.equal(seen.blocks[0].headingRows, 1, `${at}: the heading is one line`);
    assert.equal(seen.blocks[0].pastTheEdge, 0, at);
    assert.deepEqual([seen.scrollWidth, seen.innerWidth], [device.viewport.width, device.viewport.width], at);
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
  for (const signedIn of [true, false]) {
    const { page, problems, close } = await open(s.base, '/quiz', { signedIn });
    const link = page.locator('footer.pagefoot a', { hasText: 'Release notes' });
    assert.equal(await link.getAttribute('href'), NOTES);
    const height = await link.evaluate((el) => el.getBoundingClientRect().height);
    assert.ok(height >= 44, `the link is 44 px to tap (${height})`);
    const asked = [];
    page.on('request', (r) => asked.push(new URL(r.url()).pathname));
    const [response] = await Promise.all([page.waitForNavigation({ waitUntil: 'load' }), link.click()]);
    assert.match(response.headers()['x-site-shell'] ?? '', /; app=quiz$/, 'a page load, composed, not a client-side move');
    await page.waitForFunction(() => Object.keys(document.body).some((k) => k.startsWith('__reactFiber$')));
    await settled(page, signedIn);
    const seen = await read(page);
    await close();
    assert.deepEqual(said(seen), V1_BLOCKS, signedIn ? 'signed in' : 'signed out');
    // Signed out on the live host only the page itself is open to the visitor (docs/adr/0038):
    // no page data of it is asked for, before the click or after.
    assert.deepEqual(asked.filter((p) => p.startsWith(`${NOTES}.`)), [], 'no /quiz/release-notes.txt');
    assert.deepEqual(problems.filter((p) => !/api\/me/.test(p)), []);
  }
});

test('Back to the page after a reload on another page of the app: the page is fetched again for its notes', async (t) => {
  storeLocally({ 'release-notes': V1 }, PREPROD);
  const s = await session(t, [APP, SHELL], PREPROD);
  const { page, problems, close } = await open(s.base, NOTES, { navigableTo: ['/quiz/history', NOTES] });
  assert.deepEqual(said(await read(page)), V1_BLOCKS);
  // History is a client-side move (a <Link> of the masthead). The reload there starts a document
  // that was never served the notes; Back then renders this page in the browser.
  await page.click('header.masthead .who a[href="/quiz/history"]');
  await page.waitForFunction(() => location.pathname === '/quiz/history');
  await page.waitForFunction(() => document.querySelector('.relnotes') === null);
  await page.reload({ waitUntil: 'load' });
  await settled(page);
  const started = await page.evaluate(() => performance.timeOrigin);
  const asked = [];
  page.on('request', (r) => asked.push([new URL(r.url()).pathname, r.resourceType()]));
  await page.goBack();
  await page.waitForFunction((want) => location.pathname === want, NOTES);
  await page.waitForFunction(() => document.querySelectorAll('.relnotes ol.notes > li').length === 2, null, { timeout: 10_000 });
  await page.waitForTimeout(300);
  const seen = await read(page);
  const sameLoad = (await page.evaluate(() => performance.timeOrigin)) === started;
  await close();
  assert.deepEqual(asked.filter(([path]) => path === NOTES), [[NOTES, 'fetch']], 'the page was asked for once, by the page itself');
  assert.deepEqual(said(seen), V1_BLOCKS, 'the notes are back, not the line the page was built with');
  assert.equal(seen.text.includes(NONE), false);
  assert.equal(sameLoad, true, 'and this was a move inside the app, not a page load');
  assert.deepEqual(problems, []);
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
  assert.deepEqual(said(onLive), [['v1.0.0 \u00b7 2 January 2027', [ADDED]], ['Before v1.0.0', BEFORE]]);
  assert.equal(onLive.asOf, 'Last updated 2 January 2027.');
  assert.equal(onLive.text.includes('30 December 2026'), false, 'nothing of pre-prod\'s record');
  const preprod = await open((await session(t, [APP, SHELL], PREPROD)).base, NOTES);
  const onPreprod = await read(preprod.page);
  await preprod.close();
  assert.deepEqual(said(onPreprod), V1_BLOCKS);
  assert.equal(onPreprod.text.includes('2 January 2027'), false, 'nothing of live\'s record');
});
