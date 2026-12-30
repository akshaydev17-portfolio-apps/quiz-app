// The Quiz Room's release-notes page, /quiz/release-notes.
//
// The page is not in the export. site-shell draws it, the same template for every app
// (akshaydev17-portfolio-apps/site-themes, README "Release notes"): this Worker reads the
// notes from its environment's switch store and hands them to env.SHELL.releaseNotes(),
// which answers the whole page. Its layout, type and colours are not this repository's.
//
// The notes are what the portfolio-app tool's provider returns from releaseNotes() and
// nothing else: each approved line of a release, and the line of each feature whose switch
// is on in this environment. A switch that is off, or not released, is not in what the
// provider returns, and the name of a switch never is. The grouping and the headings are
// the tool's too, from the provider file's releaseNoteBlocks(). This file works out no
// heading and no order.
//
// No `live` option is passed, so no version is marked as the running one.
import { createFlagsProvider, releaseNoteBlocks } from './flags-provider.mjs';
import { ICON } from './icon.mjs';

/** The page's path as worker.js sees it, with the /quiz prefix already taken off. */
export const NOTES_PATH = '/release-notes';
/** The same path on the site: the page's one address. */
const PAGE_PATH = `/quiz${NOTES_PATH}`;
/** The other forms of the address, which are sent to the one above. */
export const OTHER_FORMS = [`${NOTES_PATH}/`, `${NOTES_PATH}.html`];

const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);

let bound = null; // { store, declared, provider }

/**
 * The tool's provider for this environment's switch store (`store` is env.FLAGS), one for
 * the life of the running copy. `declared` is this build's flags.json. The app has no
 * feature switch yet, so nothing here asks whether one is on: the provider is used for
 * its releaseNotes() alone, which reads the store's "release-notes" and "state" keys and
 * never writes.
 */
export function notesProvider(store, declared) {
  if (!bound || bound.store !== store || bound.declared !== declared) bound = { store, declared, provider: createFlagsProvider({ declared, store }) };
  return bound.provider;
}

/**
 * The notes as site-shell takes them: the tool's blocks in its order, and when they last
 * changed. No block when nothing is recorded, or the store is unbound or cannot be read.
 */
async function read(store, declared) {
  let notes = null;
  try {
    notes = await notesProvider(store, declared).releaseNotes();
  } catch (err) {
    console.error('release notes: could not be read:', String(err));
  }
  const blocks = releaseNoteBlocks(notes).map(({ heading, notes: lines }) => ({ heading, notes: lines }));
  return { blocks, updated: typeof notes?.updated === 'string' ? notes.updated : null };
}

/**
 * The same notes as a bare list, with no styling: what is answered when site-shell cannot
 * draw the page. Every value is written as text: a note is stored text, and the store can
 * be changed outside the tool.
 */
function barePage({ blocks }) {
  const list = blocks.map(({ heading, notes }) => `<h2>${esc(heading)}</h2><ul>${notes.map((line) => `<li>${esc(line)}</li>`).join('')}</ul>`).join('\n');
  const main = list ? `<main data-release-notes>\n${list}\n</main>` : '<p class="none" data-release-notes>No release notes yet.</p>';
  const html = `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Release notes: Quiz Room</title></head><body>\n<h1>Release notes</h1>\n${main}\n<p><a href="/quiz">Quiz Room</a></p>\n</body></html>\n`;
  return new Response(html, { headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' } });
}

/**
 * The answer for the page. `shell` is env.SHELL. It fails open: unbound, without the
 * method, unreachable or throwing, the visitor gets the bare list.
 */
export async function notesPage(shell, store, declared) {
  const data = await read(store, declared);
  if (shell) {
    try {
      return await shell.releaseNotes(data, { app: 'quiz', path: PAGE_PATH, icon: ICON });
    } catch (err) {
      console.error('site-shell: releaseNotes failed, serving the bare list:', String(err));
    }
  }
  return barePage(data);
}

/** The page for GET and HEAD; its other forms are sent to its one address, keeping the query. */
export function notesAnswer(req, url, env, declared) {
  if (req.method !== 'GET' && req.method !== 'HEAD') return new Response('Method Not Allowed', { status: 405, headers: { allow: 'GET, HEAD' } });
  if (url.pathname !== NOTES_PATH) return new Response(null, { status: 307, headers: { location: `${PAGE_PATH}${url.search}` } });
  return notesPage(env.SHELL, env.FLAGS, declared);
}
