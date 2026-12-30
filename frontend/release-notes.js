// The Quiz Room's release-notes page, /quiz/release-notes.
//
// The page is built once (app/release-notes/page.tsx) and says there are no notes yet.
// When this environment's switch store holds notes for visitors, worker.js writes them in
// place of that line as it serves the page. What it writes is what the portfolio-app
// tool's provider returns from releaseNotes() and nothing else: each approved line of a
// release, and the line of each feature whose switch is on in this environment. A switch
// that is off, or not released, is not in what the provider returns, and the name of a
// switch never is.
//
// The grouping and the headings are the tool's too, from the provider file's
// releaseNoteBlocks(): one block for each version, the highest first, headed
// "v1.0.0 · 30 December 2026" (the version and the day this environment recorded it),
// then one block for everything from before versions, headed "Before v1.0.0". A store
// that has recorded no version yet gives one block for each day instead. This file works
// out no heading and no order: it writes each block's heading and its lines as they come.
//
// Every value is written as text: a note is stored text, and the store can be changed
// outside the tool.
import { createFlagsProvider, longDate, releaseNoteBlocks } from './flags-provider.mjs';
import { NO_NOTES } from './release-notes-slot.mjs';

export { NO_NOTES };
/** The page's path as worker.js sees it, with the /quiz prefix already taken off. */
export const NOTES_PATH = '/release-notes';

const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);

/** The line under the notes that says when they last changed; empty when `updated` is not a time. */
function asOf(updated) {
  const day = typeof updated === 'string' ? updated.slice(0, 10) : '';
  const text = longDate(day);
  // longDate gives a day it cannot read back as it is: that is not a day to show
  return text === day ? '' : `\n<p class="asof">Last updated <time datetime="${day}">${text}</time>.</p>`;
}

/**
 * The notes as markup: the provider's blocks in the order it gives them, each its heading
 * and then its lines. Empty when there are none. `notes` is what the provider's
 * releaseNotes() returned.
 */
export function notesHtml(notes) {
  const blocks = releaseNoteBlocks(notes);
  if (blocks.length === 0) return '';
  const items = blocks.map(({ heading, notes: lines }) => `<li><h3>${esc(heading)}</h3><ul>${lines.map((line) => `<li>${esc(line)}</li>`).join('')}</ul></li>`).join('\n');
  return `<ol class="notes" data-release-notes>\n${items}\n</ol>${asOf(notes.updated)}`;
}

/** The page with `notes` written into it; as built when there are none, or when it has no place for them. */
export function withNotes(html, notes) {
  const list = notesHtml(notes);
  return list ? html.replace(NO_NOTES, () => list) : html;
}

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
 * The release-notes page with this environment's notes written into it. `asset` fetches
 * the page as built. The page is one file and the notes change without a deploy, so the
 * answer carries no validator: a browser must never revalidate it into a 304 on the
 * file's own etag. When the notes cannot be read, or the store is not bound, the page is
 * served as built, which says there are none.
 */
export async function notesPage(asset, store, declared) {
  const res = await asset();
  const type = res.headers.get('content-type') || '';
  if (res.status !== 200 || !type.startsWith('text/html')) return res;
  let notes = null;
  try {
    notes = await notesProvider(store, declared).releaseNotes();
  } catch (err) {
    console.error('release notes: could not be read, serving the page as built:', String(err));
  }
  const headers = new Headers(res.headers);
  for (const name of ['content-length', 'etag', 'last-modified']) headers.delete(name);
  return new Response(withNotes(await res.text(), notes), { status: res.status, statusText: res.statusText, headers });
}
