'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import { dismissAlert, getAlerts } from '../../lib/api';
import {
  ALERT_DISMISS, ALERT_LABEL, ALERT_LINK, ALERT_RECHECK_MS, alertHref, alertKey, alertsShown, alertText,
} from '../../lib/alerts';
import type { MarkingAlert } from '../../lib/types';

/**
 * The banners under the masthead of the quiz home, History and a results page: one for each
 * alert the app has raised about the reader's own quizzes whose problem still stands (ADR 0033).
 * Marking stopped before it finished a quiz, or an answer of it couldn't be marked.
 *
 * The server decides what is shown, and reading it writes nothing there. So a banner is gone by
 * itself once its problem is over: while one shows, the page asks again every minute and when
 * the tab is looked at again. Dismissing one is stored with the alert, so it stays away on every
 * device.
 *
 * `signedIn` is false until the page knows someone is signed in: a signed-out visitor is asked
 * nothing. `open` is the attempt whose results this page is: banners about that quiz are left
 * out there, because the note under the page's title already says what they would. Banners
 * about the reader's other quizzes show as everywhere else.
 *
 * A failed read or dismissal changes nothing on the page. The banner repeats what the results
 * page and the email say, so an error here is not worth a message of its own.
 */
export default function MarkingAlerts({ signedIn, open }: { signedIn: boolean; open?: string | null }) {
  const [listed, setAlerts] = useState<MarkingAlert[]>([]);
  const alerts = alertsShown(listed, open);
  const showing = alerts.length > 0;

  const read = useCallback(() => {
    getAlerts().then((got) => setAlerts(got.alerts ?? []), () => {});
  }, []);

  useEffect(() => {
    if (!signedIn) return;
    read();
    const onVisible = () => {
      if (document.visibilityState === 'visible') read();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  }, [signedIn, read]);

  useEffect(() => {
    if (!signedIn || !showing) return;
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') read();
    }, ALERT_RECHECK_MS);
    return () => clearInterval(timer);
  }, [signedIn, showing, read]);

  function dismiss(alert: MarkingAlert) {
    setAlerts((shown) => shown.filter((a) => alertKey(a) !== alertKey(alert)));
    dismissAlert(alert.attempt_id, alert.kind).then((got) => setAlerts(got.alerts ?? []), () => {});
  }

  if (!showing) return null;
  return (
    <section className="alerts" aria-label="Marking alerts">
      {alerts.map((alert) => {
        const text = alertText(alert);
        return (
          <div key={alertKey(alert)} className={`alert ${alert.kind}`} role="status">
            <div className="alert-body">
              <span className="mc alert-label">{ALERT_LABEL[alert.kind]}</span>
              <p>
                {text.before}
                <strong>{text.quiz}</strong>
                {text.after}
              </p>
            </div>
            <div className="alert-actions">
              <Link className="btn" href={alertHref(alert)}>{ALERT_LINK}</Link>
              <button className="btn ghost" onClick={() => dismiss(alert)}>{ALERT_DISMISS}</button>
            </div>
          </div>
        );
      })}
    </section>
  );
}
