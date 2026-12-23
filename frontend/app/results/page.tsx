'use client';

import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useState } from 'react';
import { countUnanswered } from '../../lib/answers';
import { ApiError, getMarking, getMe, getResults, isSessionExpired, retryMarking, signOut } from '../../lib/api';
import { letter } from '../../lib/letters';
import {
  markingNote,
  markingOf,
  MarkPoller,
  refusalNotes,
  RETRY_FAILED,
  RETRY_LABEL,
  retryOffer,
  STATUS_BADGE,
  STATUS_NOTE,
  statusOf,
  takeRefusals,
  withMarking,
} from '../../lib/marking';
import { formatScore, isMarked, NOT_MARKED, percent, scoreLabel } from '../../lib/score';
import { clearReauthFlag, handleSessionExpired } from '../../lib/session';
import type { ChoiceResult, Marking, Me, Results, SubjectiveResult } from '../../lib/types';
import Markdown from '../components/Markdown';
import ModelAnswer from '../components/ModelAnswer';
import MarkingAlerts from '../components/MarkingAlerts';
import Masthead, { type Crumb } from '../components/Masthead';
import SignInAgain from '../components/SignInAgain';

/** This page in the site path, after "Quiz Room". */
const TAIL: Crumb[] = [{ label: 'Results' }];

type Option = ChoiceResult['options'][number];

/** The attempt's scoring rule, as the one small line under the quiz title says it. */
const SCORING_LINE = {
  negative_marking: 'Scoring: negative marking',
  all_or_nothing: 'Scoring: all-or-nothing',
  partial: 'Scoring: partial credit',
} as const;

/** How one option is marked. Without the answer key only the reader's own picks show. */
function optionMark(o: Option, reveal: boolean): { cls: string; tag: string } {
  if (!reveal) return { cls: '', tag: o.selected ? 'your pick' : '' };
  if (o.selected && o.correct) return { cls: 'hit', tag: 'your pick ✓' };
  if (o.selected) return { cls: 'wrong', tag: 'your pick ✗' };
  if (o.correct) return { cls: 'missed', tag: 'correct, missed' };
  return { cls: '', tag: '' };
}

/**
 * The badge a written answer carries, by how it stands (see `WrittenEvaluation`). One without a
 * mark says in words which of the five it is (`MarkingStatus`), never by colour alone.
 */
function writtenMark(q: SubjectiveResult): { cls: string; text: string } {
  const outOf = q.points === null ? '' : `/${formatScore(q.points)}`;
  const got = q.awarded_points ?? 0;
  const status = statusOf(q);
  if (status) return { cls: 'wait', text: `${STATUS_BADGE[status]} · –${outOf}` };
  switch (q.evaluation) {
    case 'marked': {
      const cls = q.points !== null && got >= q.points ? 'ok' : got > 0 ? 'part' : 'bad';
      return { cls, text: `AI-marked · ${formatScore(got)}${outOf}` };
    }
    case 'flagged':
      return { cls: 'bad', text: `Flagged for review · 0${outOf}` };
    case 'blank':
      return { cls: 'blank', text: `Blank · 0${outOf}` };
    default:
      return { cls: 'blank', text: 'Not marked' };  // taken before written answers were marked
  }
}

/** What the solver is told under an answer flagged before "couldn’t be marked" existed. */
const FLAGGED_NOTE = 'The AI evaluator could not mark this answer, so it scores 0 and is flagged for review.';

/** What a written answer needs to offer its retry: see `ResultsView`. */
type Retrying = {
  /** A retry is on its way: every retry button waits for it. */
  busy: boolean;
  /** What the last retry of this answer came to, when there is something to say. */
  said?: string;
  onRetry: () => void;
};

/**
 * A written (subjective) question: its marks out of 4 from the AI evaluator, never below 0, with
 * the evaluator's short feedback once marked. The solver's text shows exactly as typed (plain, not
 * Markdown), and so does the feedback; the model answer and explanation follow reveal_answers.
 *
 * One that couldn't be marked offers "Retry marking" with the tries left today, or says in its
 * place why there is none (the tries are used up and when they return; the answer is too long).
 * The server decides all of it, and decides again when the button is pressed.
 */
function WrittenCard({ q, index, reveal, retrying }: { q: SubjectiveResult; index: number; reveal: boolean; retrying: Retrying }) {
  const mark = writtenMark(q);
  const status = statusOf(q);
  const note = status ? STATUS_NOTE[status] : q.evaluation === 'flagged' ? FLAGGED_NOTE : undefined;
  const offer = retryOffer(q);
  return (
    <div className="card rq">
      <div className="rq-head">
        <span className="n">{String(index + 1).padStart(2, '0')}</span>
        <h3>
          <Markdown text={q.prompt} />
        </h3>
        <span className={`mark ${mark.cls}`}>{mark.text}</span>
      </div>
      <div className="answer-block">
        <span className="mc lab">Your answer</span>
        {q.text_answer ? <div className="typed">{q.text_answer}</div> : <div className="none">Left blank</div>}
      </div>
      {q.feedback && (
        <div className="answer-block feedback">
          <span className="mc lab">Feedback · AI evaluator</span>
          <div className="typed">{q.feedback}</div>
        </div>
      )}
      {note && <p className="written-note">{note}</p>}
      {offer?.button && (
        <div className="retry">
          <button className="btn ghost" disabled={retrying.busy} onClick={retrying.onRetry}>{RETRY_LABEL}</button>
          <span className="mc">{offer.left}</span>
        </div>
      )}
      {offer && !offer.button && <p className="written-note">{offer.text}</p>}
      {/* Always in the page for such an answer, so a screen reader hears what a retry came to. */}
      {status === 'could_not_be_marked' && (
        <p className="written-note" role="status">{retrying.said}</p>
      )}
      {reveal && q.model_answer && <ModelAnswer text={q.model_answer} />}
      {reveal && q.explanation && (
        <div className="expl">
          <Markdown text={q.explanation} />
        </div>
      )}
    </div>
  );
}

function QuestionCard({ q, index, reveal }: { q: ChoiceResult; index: number; reveal: boolean }) {
  const blank = !q.options.some((o) => o.selected);
  const [markCls, markText] = q.is_correct
    ? ['ok', 'Correct']
    : blank
      ? ['blank', 'Blank']
      : ['bad', 'Incorrect'];
  return (
    <div className="card rq">
      <div className="rq-head">
        <span className="n">{String(index + 1).padStart(2, '0')}</span>
        <h3>
          <Markdown text={q.prompt} />
        </h3>
        <span className={`mark ${markCls}`}>
          {markText} · {formatScore(q.awarded_points)}/{formatScore(q.points)}
        </span>
      </div>
      {q.options.map((o, i) => {
        const { cls, tag } = optionMark(o, reveal);
        return (
          <div key={o.id} className={cls ? `ropt ${cls}` : 'ropt'}>
            <span className="letter">{letter(i)}</span>
            <div>
              <Markdown text={o.body} />
            </div>
            <span className="mc tag">{tag}</span>
          </div>
        );
      })}
      {reveal && q.explanation && (
        <div className="expl">
          <Markdown text={q.explanation} />
        </div>
      )}
    </div>
  );
}

function ResultsView() {
  const router = useRouter();
  const params = useSearchParams();
  const attemptId = params.get('attempt');
  const [me, setMe] = useState<Me | null>(null);
  const [results, setResults] = useState<Results | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expired, setExpired] = useState(false);
  // Is the page still asking for new marks? While it is, it says that it updates by itself.
  const [watching, setWatching] = useState(false);
  // The reading the page asks on from: the one it loaded with, then the one each retry answers
  // with. A new one starts the asking afresh, also after it had stopped for good.
  const [askFrom, setAskFrom] = useState<Marking | null>(null);
  // The question whose retry is on its way, and what the last retry of each answer came to.
  const [retrying, setRetrying] = useState<number | null>(null);
  const [said, setSaid] = useState<Record<number, string>>({});

  useEffect(() => {
    if (!attemptId) {
      setError('No such attempt');
      return;
    }
    Promise.all([getMe(), getResults(attemptId)]).then(
      ([m, r]) => {
        clearReauthFlag();
        setMe(m);
        setResults(r);
        setAskFrom(markingOf(r));
        // What History's "Retry marking" was refused for this attempt, said under each answer.
        setSaid(refusalNotes(takeRefusals(window.sessionStorage, attemptId)));
      },
      (err) => {
        if (isSessionExpired(err)) {
          setExpired(true);
          handleSessionExpired();
        } else if (err instanceof ApiError && err.status === 409) {
          // Still open: there are no results yet, the quiz itself is where it goes on.
          router.replace(`/play?attempt=${encodeURIComponent(attemptId)}`);
        } else setError(err instanceof Error ? err.message : 'Something went wrong');
      },
    );
  }, [attemptId, router]);

  // While a written answer is still to be marked, ask for the marks again and lay each new
  // reading over the page: marks and score change in place, and nothing reloads. The request is
  // a read (the server never starts marking for it) and it ends by itself; see `MarkPoller`.
  useEffect(() => {
    if (!attemptId || !askFrom) return;
    const poller = new MarkPoller(askFrom, {
      read: () => getMarking(attemptId),
      onChange: (marking) => setResults((r) => r && withMarking(r, marking)),
      onStop: (why) => {
        setWatching(false);
        // No reload here: the banner's link is the way back in, when the reader wants it.
        if (why === 'signed_out') setExpired(true);
      },
      hidden: () => document.visibilityState === 'hidden',
    });
    const onVisibility = () => poller.visibilityChanged();
    document.addEventListener('visibilitychange', onVisibility);
    poller.start();
    setWatching(poller.active);
    return () => {
      document.removeEventListener('visibilitychange', onVisibility);
      poller.stop();
    };
  }, [attemptId, askFrom]);

  // Ask for one answer that couldn't be marked to be marked again. The server answers at once
  // with the marking as it stands: an accepted answer reads "Being marked", and the asking above
  // starts again from that reading, so its mark arrives without a reload. A refusal changes
  // nothing and is said under the answer.
  async function retry(questionId: number) {
    if (!attemptId || retrying !== null) return;
    setRetrying(questionId);
    setSaid((s) => ({ ...s, [questionId]: '' }));
    try {
      const got = await retryMarking(attemptId, questionId);
      setResults((r) => r && withMarking(r, got.marking));
      setAskFrom(got.marking);
      setSaid((s) => ({ ...s, ...refusalNotes(got.refused) }));
    } catch (err) {
      if (isSessionExpired(err)) {
        setExpired(true);
        handleSessionExpired();
      } else setSaid((s) => ({ ...s, [questionId]: RETRY_FAILED }));
    }
    setRetrying(null);
  }

  // Every blank question: a choice one (it cost −2) and a written one (it scored 0, never less).
  const unanswered = results ? countUnanswered(results.questions) : 0;
  const note = results ? markingNote(markingOf(results).answers) : [];

  return (
    <div className="frame">
      <Masthead me={me} onSignOut={signOut} tail={TAIL} />
      {expired && <SignInAgain />}
      <MarkingAlerts signedIn={!!me && !expired} open={attemptId} />
      {error && <div className="banner">{error}</div>}
      {!error && !expired && !results && <p className="mc">Loading…</p>}
      {results && (
        <>
          <div className="kicker">{results.set.topic} · Results</div>
          <h2 className="hl">{results.set.name}</h2>
          {isMarked(results.attempt.max_score) && (
            <p className="written-note scoring">{SCORING_LINE[results.set.scoring_policy]}</p>
          )}
          {results.attempt.status === 'expired' && (
            <div className="banner">Time’s up — your saved answers were submitted automatically</div>
          )}
          {/* Always in the page, so a screen reader hears it change as marks arrive. */}
          <div aria-live="polite">
            {note.length > 0 && (
              <p className="written-note provisional">
                {note.join(' ')}
                {watching && ' This page updates by itself as marks arrive.'}
              </p>
            )}
          </div>
          <div className="stats">
            {isMarked(results.attempt.max_score) ? (
              <>
                <div>
                  <span className="v">
                    {formatScore(results.attempt.score)} / {formatScore(results.attempt.max_score)}
                  </span>
                  <span className="k">{scoreLabel(results.attempt.provisional)}</span>
                </div>
                <div>
                  <span className="v">{formatScore(percent(results.attempt.score, results.attempt.max_score))}%</span>
                  <span className="k">Percent</span>
                </div>
                <div>
                  <span className="v">{unanswered}</span>
                  <span className="k">Unanswered</span>
                </div>
              </>
            ) : (
              <div>
                <span className="v">{NOT_MARKED}</span>
                <span className="k">Score</span>
              </div>
            )}
          </div>
          {results.questions.map((q, i) =>
            q.kind === 'subjective' ? (
              <WrittenCard key={q.id} q={q} index={i} reveal={results.set.reveal_answers}
                           retrying={{ busy: retrying !== null, said: said[q.id], onRetry: () => void retry(q.id) }} />
            ) : (
              <QuestionCard key={q.id} q={q} index={i} reveal={results.set.reveal_answers} />
            ),
          )}
          <p>
            <Link className="btn ghost" href="/" style={{ display: 'inline-block', textDecoration: 'none' }}>
              Back to quizzes
            </Link>
          </p>
        </>
      )}
    </div>
  );
}

export default function ResultsPage() {
  return (
    // The masthead is the fallback so it is in the exported page, where site-shell fills
    // its site path; this page's content needs the query string, so it renders on the client.
    <Suspense fallback={<div className="frame"><Masthead me={null} onSignOut={signOut} tail={TAIL} /></div>}>
      <ResultsView />
    </Suspense>
  );
}
