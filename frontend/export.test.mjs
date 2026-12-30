// The static export carries no theme of its own: site-shell owns the boot
// script, the theme tokens and the picker's definition, and adds them at the
// edge (worker.js). What the export must still carry is the picker element and
// the Classic Light fallback for when site-shell is absent.
//
//   npm run build && npm run test:export
import assert from 'node:assert/strict';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { before, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { NO_NOTES } from './release-notes-slot.mjs';

const out = join(dirname(fileURLToPath(import.meta.url)), 'out');
// The shared token names (site-themes' catalogue).
const TOKENS = ['surface', 'surface-2', 'card', 'text', 'text-body', 'text-muted', 'line', 'line-strong', 'card-line',
  'card-line-hover', 'accent', 'focus', 'danger', 'warn', 'ok', 'shadow-rest', 'shadow-hover', 'radius-card',
  'font-serif', 'font-mono'];

const walk = (dir) => readdirSync(dir, { withFileTypes: true })
  .flatMap((e) => (e.isDirectory() ? walk(join(dir, e.name)) : [join(dir, e.name)]));
let files;
before(() => {
  assert.ok(existsSync(join(out, 'index.html')), 'no static export: run `npm run build` first');
  files = walk(out);
});
const pages = () => files.filter((f) => f.endsWith('.html'));
const sheets = () => files.filter((f) => f.endsWith('.css'));

/** Every rule in a minified stylesheet, as { selector, body }, at-rule blocks flattened. */
function rules(css) {
  const found = [];
  const re = /([^{}]+)\{([^{}]*)\}/g;
  for (const m of css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(re)) found.push({ selector: m[1].trim(), body: m[2] });
  return found;
}

test('no exported page carries a theme boot script or theme tokens of its own', () => {
  assert.ok(pages().length >= 10, 'the quiz pages were exported');
  for (const file of pages()) {
    const html = readFileSync(file, 'utf8');
    const head = html.slice(0, html.indexOf('</head>'));
    assert.equal(html.includes('__siteThemeBoot'), false, `${relative(out, file)}: no bundled boot script`);
    assert.equal(head.includes('data-site-shell'), false, `${relative(out, file)}: site-shell's block is added at the edge, not built in`);
    assert.equal(/<style[^>]*>[^<]*--surface:/.test(head), false, `${relative(out, file)}: no inline theme tokens`);
  }
});

// Every page prerenders its masthead (the pages that read the query string have
// it as their Suspense fallback), so site-shell finds the site path slot in each.
const MASTHEAD_PAGES = ['index.html', 'set.html', 'play.html', 'results.html', 'history.html', 'admin.html', 'admin/edit.html',
  'admin/evaluators.html',
  'view.html', 'signin.html', 'release-notes.html'];

test('every page declares the tab icon inline, so it never requests a path outside /quiz', () => {
  for (const file of pages()) {
    const head = readFileSync(file, 'utf8').split('</head>')[0];
    const icons = [...head.matchAll(/<link rel="icon"[^>]*>/g)].map((m) => m[0]);
    assert.equal(icons.length, 1, `${relative(out, file)}: one icon link`);
    assert.match(icons[0], /href="data:image\/svg\+xml,/, `${relative(out, file)}: an inline SVG icon`);
  }
});

test('every page\'s masthead renders the plain <site-theme-picker hide-label> element', () => {
  for (const name of MASTHEAD_PAGES) {
    const html = readFileSync(join(out, name), 'utf8');
    assert.match(html, /<site-theme-picker hide-label=""><\/site-theme-picker>/, name);
  }
});

test('every page\'s masthead has one site path slot, empty until site-shell fills it', () => {
  for (const name of MASTHEAD_PAGES) {
    const html = readFileSync(join(out, name), 'utf8');
    const slots = [...html.matchAll(/<site-slot name="site-path" data-tail="[^"]*"[^>]*>([\s\S]*?)<\/site-slot>/g)];
    assert.equal(slots.length, 1, `${name}: one site path slot`);
    assert.equal(slots[0][1], '', `${name}: no fallback of the app's own`);
    assert.ok(html.indexOf('<site-slot') > html.indexOf('<header class="masthead">'), `${name}: the slot is in the masthead`);
  }
});

// The pages a signed-out visitor can reach prerender neither set of masthead links: which one
// applies is known only once /me answers, so neither History/Sign out nor Sign in flashes wrongly.
test('the home page, View and the release notes prerender no sign-in links; protected pages keep History and Sign out', () => {
  for (const name of ['index.html', 'view.html', 'signin.html', 'release-notes.html']) {
    const html = readFileSync(join(out, name), 'utf8');
    assert.equal(/>(History|Sign out|Sign in)</.test(html), false, `${name}: no masthead links before /me answers`);
  }
  for (const name of ['set.html', 'results.html', 'history.html']) {
    const html = readFileSync(join(out, name), 'utf8');
    assert.match(html, />History</, name);
    assert.match(html, />Sign out</, name);
  }
});

// The release-notes page is built with one line where its notes go; worker.js replaces that
// exact text with the notes of the switch store (release-notes.js). So the export must hold
// it once, byte for byte, inside the page's place for the notes, and in no other page.
test('the release-notes page is built with the one line the Worker replaces, once, in its place for the notes', () => {
  const html = readFileSync(join(out, 'release-notes.html'), 'utf8');
  assert.equal(html.split(NO_NOTES).length - 1, 1, 'the line, exactly once');
  assert.ok(html.includes(`<div class="relnotes" data-notes-slot="">${NO_NOTES}</div>`), 'inside the place the page reads its notes from');
  assert.match(html, /<h2 class="hl">Release notes<\/h2>/);
  assert.equal(/v\d+\.\d+\.\d+/.test(html.split('<body')[1].split('<script')[0]), false, 'no version is built into the page: the notes are the store\'s');
  for (const file of pages()) {
    if (relative(out, file) !== 'release-notes.html') assert.equal(readFileSync(file, 'utf8').includes('data-release-notes'), false, relative(out, file));
  }
});

// A plain link, not a <Link>: following it loads the page from the Worker, which is what
// writes the notes into it, and asks for no /quiz/release-notes.txt, which a signed-out
// visitor of the live host could not be given (docs/adr/0038).
test('the quiz home links the release notes at its foot with a plain link to /quiz/release-notes', () => {
  const html = readFileSync(join(out, 'index.html'), 'utf8');
  assert.ok(html.includes('<footer class="pagefoot"><a class="linkbtn" href="/quiz/release-notes">Release notes</a></footer>'));
  assert.equal(html.split('release-notes').length - 1, 1, 'named once in the page as built: nothing prefetches its page data');
});

test('the CSS declares the shared tokens only in the :where(:root) Classic Light fallback', () => {
  const all = sheets().flatMap((f) => rules(readFileSync(f, 'utf8')));
  const declaring = all.filter((r) => TOKENS.some((t) => new RegExp(`(^|;)\\s*--${t}\\s*:`).test(r.body)));
  assert.deepEqual([...new Set(declaring.map((r) => r.selector))], [':where(:root)'], 'no theme rule ships in the app CSS');
  const fallback = declaring[0].body;
  for (const t of TOKENS) assert.match(fallback, new RegExp(`(^|;)--${t}:`), `the fallback defines --${t}`);
  assert.match(fallback, /--surface:#EEF1F8/i, 'the fallback is Classic Light');
  assert.equal(all.some((r) => r.selector.includes('[data-theme')), false, 'no per-theme selectors in the app CSS');
});
