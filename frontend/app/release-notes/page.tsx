'use client';

import Link from 'next/link';
import { useEffect, useMemo, useState } from 'react';
import { getMe, isSignedOut, signOut } from '../../lib/api';
import type { Me } from '../../lib/types';
import { NO_NOTES } from '../../release-notes-slot.mjs';
import Masthead, { type Crumb, type Session } from '../components/Masthead';

/** This page in the site path, after "Quiz Room". */
const TAIL: Crumb[] = [{ label: 'Release notes' }];

/** next.config.mjs `basePath`: where this app's pages are served on the site. */
const BASE_PATH = '/quiz';

/** Shown when the page was reached without a page load and its notes could not be fetched. */
const NOT_LOADED = '<p class="none">The release notes could not be loaded. Reload the page to try again.</p>';

/**
 * The notes as the Worker wrote them into a release-notes page this tab loaded: undefined
 * until one is read. The export holds only "No release notes yet."; the notes themselves
 * are in the environment's switch store and are written into the page as it is served
 * (worker.js, release-notes.js). So they exist in the HTML the Worker sends and nowhere
 * in this bundle.
 */
let served: string | undefined;

/** What the Worker put where the notes go in `doc`, or null when `doc` has no such place. */
function readNotes(doc: ParentNode): string | null {
  const slot = doc.querySelector('[data-notes-slot]');
  return slot?.querySelector('[data-release-notes]') ? slot.innerHTML : null;
}

/**
 * The markup to render first. In the build there is no document: the page is exported with
 * the line that says there are no notes, which the Worker replaces. On the first client
 * render after a page load the document is still the one the Worker sent, so the notes in
 * it are read before React takes the page over and rendered as they are. Reached by a
 * client-side navigation there is no such document: empty, until the page is fetched.
 */
function initialNotes(): string {
  if (typeof document === 'undefined') return NO_NOTES;
  served ??= readNotes(document) ?? undefined;
  return served ?? '';
}

/**
 * The release notes: what has changed in the Quiz Room, by version. Anyone who can open
 * the quiz home can open it. The blocks, their headings and their order are written by the
 * Worker from the portfolio-app tool's provider; this page gives them their place, between
 * the masthead and the way back, and never rewrites them: the place renders through
 * dangerouslySetInnerHTML with suppressHydrationWarning, like the masthead's site path.
 */
export default function ReleaseNotes() {
  const [me, setMe] = useState<Me | null>(null);
  const [session, setSession] = useState<Session>('pending');
  const [notes, setNotes] = useState(initialNotes);
  // One object per markup: React sets innerHTML again whenever this object is a new one.
  const html = useMemo(() => ({ __html: notes }), [notes]);

  useEffect(() => {
    // Only for the masthead: the notes are the same for everyone.
    getMe().then(
      (m) => {
        setMe(m);
        setSession('signed-in');
      },
      (err) => setSession(isSignedOut(err) ? 'signed-out' : 'signed-in'),
    );
  }, []);

  useEffect(() => {
    if (served !== undefined) return;
    let live = true;
    fetch(`${BASE_PATH}/release-notes`, { credentials: 'same-origin' })
      .then((res) => {
        if (!res.ok || !(res.headers.get('content-type') ?? '').startsWith('text/html')) throw new Error('no page');
        return res.text();
      })
      .then((text) => {
        const read = readNotes(new DOMParser().parseFromString(text, 'text/html'));
        if (read === null) throw new Error('no notes in the page');
        served = read;
        if (live) setNotes(read);
      })
      .catch(() => {
        if (live) setNotes(NOT_LOADED);
      });
    return () => {
      live = false;
    };
  }, []);

  return (
    <div className="frame">
      <Masthead me={me} onSignOut={signOut} tail={TAIL} session={session} />
      <h2 className="hl">Release notes</h2>
      <p className="standfirst">What has changed in the Quiz Room, newest first.</p>
      {notes === '' && <p className="mc">Loading…</p>}
      <div className="relnotes" data-notes-slot="" dangerouslySetInnerHTML={html} suppressHydrationWarning />
      <div className="view-foot">
        <Link className="btn" href="/">Back to quizzes</Link>
      </div>
    </div>
  );
}
