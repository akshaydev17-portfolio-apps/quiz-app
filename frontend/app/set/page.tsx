'use client';

import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useState } from 'react';
import { getMe, getSet, isSessionExpired, signOut, startAttempt } from '../../lib/api';
import { startWarning } from '../../lib/marking';
import { writeIntroRules } from '../../lib/score';
import type { Me, SetIntro } from '../../lib/types';
import { clearReauthFlag, handleSessionExpired } from '../../lib/session';
import Masthead, { type Crumb } from '../components/Masthead';
import SignInAgain from '../components/SignInAgain';

/** This page in the site path, after "Quiz Room". */
const TAIL: Crumb[] = [{ label: 'Quiz' }];

function Intro() {
  const router = useRouter();
  const params = useSearchParams();
  const setId = Number(params.get('id'));
  const [me, setMe] = useState<Me | null>(null);
  const [intro, setIntro] = useState<SetIntro | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [expired, setExpired] = useState(false);

  function fail(err: unknown) {
    if (isSessionExpired(err)) {
      setExpired(true);
      handleSessionExpired();
    } else setError(err instanceof Error ? err.message : 'Something went wrong');
  }

  useEffect(() => {
    if (!Number.isInteger(setId) || setId <= 0) {
      setError('No such quiz');
      return;
    }
    Promise.all([getMe(), getSet(setId)]).then(([m, s]) => {
      clearReauthFlag();
      setMe(m);
      setIntro(s);
    }, fail);
  }, [setId]);

  async function start() {
    setStarting(true);
    try {
      const session = await startAttempt(setId);
      const attempt = encodeURIComponent(session.attempt.id);
      // An open attempt whose time had run out comes back expired: show its results.
      router.push(session.attempt.status === 'in_progress' ? `/play?attempt=${attempt}` : `/results?attempt=${attempt}`);
    } catch (err) {
      setStarting(false);
      fail(err);
    }
  }

  const minutes = intro?.time_limit_minutes ?? null;
  const resuming = intro?.open_attempt_id != null;
  const attemptsLeft = intro?.max_attempts != null ? intro.max_attempts - intro.attempts_used : null;
  const noAttemptsLeft = intro !== null && !resuming && attemptsLeft !== null && attemptsLeft <= 0;
  const rules = intro && writeIntroRules(intro.question_count, intro.subjective_count);
  // Written answers could not be marked right now. Said before Start and before Resume; it
  // never stands in the way of either.
  const unavailable = (!noAttemptsLeft && intro?.marking_unavailable) || null;

  return (
    <div className="frame">
      <Masthead me={me} onSignOut={signOut} tail={TAIL} />
      <p style={{ marginBottom: 'var(--s4)' }}>
        <Link className="linkbtn" href="/">← All quizzes</Link>
      </p>
      {expired && <SignInAgain />}
      {error && <div className="banner">{error}</div>}
      {!error && !expired && !intro && <p className="mc">Loading…</p>}
      {intro && rules && (
        <div className="card intro">
          <div className="kicker">{intro.topic + (intro.subtopic ? ` › ${intro.subtopic}` : '')}</div>
          <h2 className="hl">{intro.name}</h2>
          {intro.description && <p className="standfirst">{intro.description}</p>}
          <ul className="rules">
            <li>{rules.questions}</li>
            <li>
              {minutes
                ? `${minutes}-minute time limit. When it runs out, your saved answers are submitted automatically.`
                : 'No time limit.'}
            </li>
            <li>{rules.marking}</li>
            <li>You won’t see whether an answer is right until you submit.</li>
            {attemptsLeft !== null && attemptsLeft > 0 && (
              <li>{`${attemptsLeft} of ${intro.max_attempts} attempts left.`}</li>
            )}
          </ul>
          {unavailable && (
            <p className="written-note provisional" role="note">
              {startWarning(unavailable)}
            </p>
          )}
          <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--s4)', flexWrap: 'wrap' }}>
            {noAttemptsLeft ? (
              <span className="mc">No attempts left</span>
            ) : (
              <>
                <button className="btn" onClick={start} disabled={starting}>
                  {resuming ? 'Resume' : 'Start'}
                </button>
                {minutes && !resuming && <span className="mc">The timer starts when you press Start</span>}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export default function SetPage() {
  return (
    // The masthead is the fallback so it is in the exported page, where site-shell fills
    // its site path; this page's content needs the query string, so it renders on the client.
    <Suspense fallback={<div className="frame"><Masthead me={null} onSignOut={signOut} tail={TAIL} /></div>}>
      <Intro />
    </Suspense>
  );
}
