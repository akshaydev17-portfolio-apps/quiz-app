'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { Fragment, useEffect, useState } from 'react';
import { getHistory, getMe, isSessionExpired, retryMarking, signOut } from '../../lib/api';
import { canRetry, keepRefusals, RETRY_FAILED, RETRY_LABEL } from '../../lib/marking';
import { historyParts } from '../../lib/score';
import { clearReauthFlag, handleSessionExpired } from '../../lib/session';
import type { History, Me } from '../../lib/types';
import MarkingAlerts from '../components/MarkingAlerts';
import Masthead from '../components/Masthead';
import SignInAgain from '../components/SignInAgain';

type Attempt = History['attempts'][number];

const STATUS_LABEL: Record<Attempt['status'], string> = {
  in_progress: 'In progress',
  submitted: 'Submitted',
  expired: 'Time ran out',
};

/**
 * An attempt's score cell: the score on its own line, and under it how many written answers have
 * no mark yet. Each count is one unbreakable phrase, so a narrow cell breaks the line between two
 * counts and never inside "2 awaiting".
 */
function Score({ a }: { a: Attempt }) {
  if (a.score === null || a.max_score === null) return <>—</>;
  const { line, counts } = historyParts(a.score, a.max_score, a.awaiting_count, a.unmarked_count);
  return (
    <>
      <span className="attempt-score">{line}</span>
      {counts.length > 0 && (
        <span className="attempt-counts">
          {counts.map((count, i) => (
            <Fragment key={count}>
              {i > 0 && ' '}
              <span>{count}{i < counts.length - 1 && ' ·'}</span>
            </Fragment>
          ))}
        </span>
      )}
    </>
  );
}

/** Finished attempts open their results; one still running opens the quiz. */
function attemptHref(a: Attempt): string {
  const base = a.status === 'in_progress' ? '/play' : '/results';
  return `${base}?attempt=${encodeURIComponent(a.id)}`;
}

export default function HistoryPage() {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [attempts, setAttempts] = useState<Attempt[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expired, setExpired] = useState(false);
  // The attempt whose retry is on its way (every retry button waits for it), and the attempt
  // whose retry did not get through.
  const [retrying, setRetrying] = useState<string | null>(null);
  const [unsent, setUnsent] = useState<string | null>(null);

  // One press retries every answer of the attempt that couldn't be marked and can be retried now,
  // then opens the attempt's results, where each answer shows how it stands: being marked, its
  // tries left, or why it was not retried. The server decides which answers; a second press, or
  // another tab, retries none of them twice.
  async function retry(a: Attempt) {
    if (retrying !== null) return;
    setRetrying(a.id);
    setUnsent(null);
    try {
      const got = await retryMarking(a.id);
      keepRefusals(window.sessionStorage, a.id, got.refused);
      router.push(attemptHref(a));
    } catch (err) {
      if (isSessionExpired(err)) {
        setExpired(true);
        handleSessionExpired();
      } else setUnsent(a.id);
      setRetrying(null);
    }
  }

  useEffect(() => {
    Promise.all([getMe(), getHistory()]).then(
      ([m, h]) => {
        clearReauthFlag();
        setMe(m);
        setAttempts(h.attempts);
      },
      (err) => {
        if (isSessionExpired(err)) {
          setExpired(true);
          handleSessionExpired();
        } else setError(err instanceof Error ? err.message : 'Something went wrong');
      },
    );
  }, []);

  return (
    <div className="frame">
      <Masthead me={me} onSignOut={signOut} tail={[{ label: 'History' }]} />
      <MarkingAlerts signedIn={!!me && !expired} />
      <p style={{ marginBottom: 'var(--s4)' }}>
        <Link className="linkbtn" href="/">← All quizzes</Link>
      </p>
      <h2 className="hl">History</h2>
      {expired && <SignInAgain />}
      {error && <div className="banner">{error}</div>}
      {!error && !expired && !attempts && <p className="mc">Loading…</p>}
      {attempts && attempts.length === 0 && <p className="mc">No attempts yet.</p>}
      {attempts && attempts.length > 0 && (
        <div className="table-scroll">
          <table className="table attempts">
            <thead>
              <tr>
                <th className="mc">Quiz</th>
                <th className="mc">Topic</th>
                <th className="mc">Date</th>
                <th className="mc">Status</th>
                <th className="mc num">Score</th>
              </tr>
            </thead>
            <tbody>
              {attempts.map((a) => (
                <tr key={a.id}>
                  <td>
                    <Link href={attemptHref(a)}>{a.name}</Link>
                  </td>
                  <td>{a.topic}</td>
                  <td>{new Date(a.started_at).toLocaleString()}</td>
                  <td className="mc">{STATUS_LABEL[a.status]}</td>
                  <td className="num">
                    <Score a={a} />
                    {canRetry(a) && (
                      <button className="btn ghost retry-row" disabled={retrying !== null} onClick={() => void retry(a)}>
                        {RETRY_LABEL}
                      </button>
                    )}
                    {unsent === a.id && <span className="retry-unsent" role="status">{RETRY_FAILED}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
