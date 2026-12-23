'use client';

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import {
  adminClone,
  adminDelete,
  adminImport,
  adminListSets,
  adminSendTestAlert,
  adminSetStatus,
  adminSetVisibility,
  adminTestAlertState,
  getMe,
  isSessionExpired,
  signOut,
} from '../../lib/api';
import { clearReauthFlag, handleSessionExpired } from '../../lib/session';
import { scheduledReadFailedReport, scheduledReport, sentReport, type AlertReport } from '../../lib/testAlert';
import type { AdminSets, Me, ScheduledTestAlert, TestAlertSent } from '../../lib/types';
import Masthead from '../components/Masthead';
import SignInAgain from '../components/SignInAgain';

type SetRow = AdminSets['sets'][number];

/* Outline icons, one set, recolored per state via currentColor (better-ui). */
const Icons = {
  publish: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z" />
      <path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z" />
      <path d="M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0" />
      <path d="M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5" />
    </svg>
  ),
  archive: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="3" y="4" width="18" height="4" rx="1" /><path d="M5 8v11a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8" /><path d="M10 12h4" />
    </svg>
  ),
  clone: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {/* "split" rotated 90° clockwise → a horizontal fork (stem left, branches right) */}
      <g transform="rotate(90 12 12)">
        <path d="M16 3h5v5" /><path d="M8 3H3v5" />
        <path d="M12 22v-8.3a4 4 0 0 0-1.172-2.872L3 3" /><path d="m15 9 6-6" />
      </g>
    </svg>
  ),
  trash: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 6h18" /><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" /><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" /><path d="M10 11v6M14 11v6" />
    </svg>
  ),
  upload: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><path d="M7 9l5-5 5 5" /><path d="M12 4v12" />
    </svg>
  ),
  /* Visibility: the open eye means anyone may see the set, the struck one only admins. */
  public: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z" /><circle cx="12" cy="12" r="3" />
    </svg>
  ),
  private: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M10.7 5.1A10.7 10.7 0 0 1 12 5c6.5 0 10 7 10 7a17.6 17.6 0 0 1-2.2 3.2" />
      <path d="M6.6 6.6C3.9 8.4 2 12 2 12s3.5 7 10 7a9.7 9.7 0 0 0 5.4-1.6" />
      <path d="M9.9 9.9a3 3 0 0 0 4.2 4.2" /><path d="m2 2 20 20" />
    </svg>
  ),
  edit: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 20h9" /><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
    </svg>
  ),
};

/** One send as the page shows it: what happened, the exact failure if any, and what the email states too. */
function AlertReportView({ title, report }: { title: string; report: AlertReport }) {
  return (
    <div className={`alert-report ${report.tone}`}>
      <p className="alert-head">
        <span className="mc">{title}</span>
        <span className="alert-outcome">{report.headline}</span>
      </p>
      {report.detail && <p className="alert-detail">{report.detail}</p>}
      {report.facts.length > 0 && (
        <dl className="alert-facts">
          {report.facts.map(([label, value]) => (
            <div key={label}>
              <dt className="mc">{label}</dt>
              <dd className={label === 'Send id' ? 'alert-id' : undefined}>{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {report.note && <p className="import-sub">{report.note}</p>}
    </div>
  );
}

export default function AdminPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [sets, setSets] = useState<SetRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [expired, setExpired] = useState(false);
  const [importName, setImportName] = useState<string | null>(null);
  // The test alert (docs/adr/0027): the last press of the button, and the one scheduled test.
  const [alertSent, setAlertSent] = useState<TestAlertSent | null>(null);
  const [alertError, setAlertError] = useState<string | null>(null);
  const [alertBusy, setAlertBusy] = useState(false);
  const [scheduled, setScheduled] = useState<ScheduledTestAlert | null>(null);
  const [scheduledError, setScheduledError] = useState<string | null>(null);

  const fail = useCallback((err: unknown) => {
    if (isSessionExpired(err)) {
      setExpired(true);
      handleSessionExpired();
    } else setError(err instanceof Error ? err.message : 'Something went wrong');
  }, []);

  const reload = useCallback(() => adminListSets().then((r) => setSets(r.sets)), []);
  /** Kept apart from `reload`: a failure to read it must not hide the sets. */
  const reloadScheduled = useCallback(
    () => adminTestAlertState().then(
      (r) => { setScheduled(r.scheduled); setScheduledError(null); },
      (err) => setScheduledError(err instanceof Error ? err.message : 'Something went wrong'),
    ),
    [],
  );

  useEffect(() => {
    getMe()
      .then(async (m) => {
        clearReauthFlag();
        setMe(m);
        if (m.role === 'admin') {
          reloadScheduled();
          await reload();
        }
      })
      .catch(fail);
  }, [reload, reloadScheduled, fail]);

  /** One press: the app sends, and the answer is shown where the button is. The page is not reloaded. */
  async function sendTestAlert() {
    setAlertBusy(true);
    setAlertError(null);
    try {
      setAlertSent((await adminSendTestAlert()).sent);
    } catch (err) {
      setAlertSent(null);
      if (isSessionExpired(err)) fail(err);
      else setAlertError(err instanceof Error ? err.message : 'Something went wrong');
    }
    await reloadScheduled();
    setAlertBusy(false);
  }

  /** Runs one admin action, then reloads the list whether it worked or not. */
  async function act(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await action();
    } catch (err) {
      fail(err);
    }
    try {
      await reload();
    } catch (err) {
      fail(err);
    }
    setBusy(false);
  }

  async function importFile(file: File) {
    let doc: unknown;
    try {
      doc = JSON.parse(await file.text());
    } catch (err) {
      setNotice(null);
      setError(`Not valid JSON: ${err instanceof Error ? err.message : String(err)}`);
      return;
    }
    await act(async () => {
      const made = await adminImport(doc);
      setNotice(`Imported “${made.name}” as a draft.`);
    });
  }

  function remove(id: number, name: string) {
    if (!window.confirm(`Delete “${name}” forever? This cannot be undone.`)) return;
    act(async () => {
      await adminDelete(id);
      setNotice(`Deleted “${name}”.`);
    });
  }

  const isAdmin = me?.role === 'admin';

  return (
    <div className="frame">
      <Masthead me={me} onSignOut={signOut} tail={[{ label: 'Admin' }]} />
      <p style={{ marginBottom: 'var(--s4)' }}>
        <Link className="linkbtn" href="/">← All quizzes</Link>
      </p>
      {expired && <SignInAgain />}
      {error && <div className="banner">{error}</div>}
      {me && !isAdmin && <p className="mc">Not available.</p>}
      {!me && !expired && !error && <p className="mc">Loading…</p>}
      {isAdmin && (
        <>
          <h2 className="hl">Admin</h2>
          {notice && <p className="mc" style={{ marginBottom: 'var(--s4)' }}>{notice}</p>}

          <div className="import card">
            <div className="import-left">
              <h3 className="import-title">Add a quiz set</h3>
              <span className="import-sub">
                {importName ? `↳ ${importName}` : 'Upload a JSON; it lands as a draft.'}
              </span>
            </div>
            <label className="import-btn" htmlFor="importFile">
              {Icons.upload}
              Choose file
            </label>
            <input
              id="importFile"
              type="file"
              accept="application/json,.json"
              disabled={busy}
              hidden
              onChange={(e) => {
                const file = e.target.files?.[0];
                // Clear the input so choosing the same file again (after fixing it) fires onChange.
                const input = e.target;
                if (file) {
                  setImportName(file.name);
                  importFile(file).finally(() => { input.value = ''; });
                }
              }}
            />
          </div>

          <div className="import card">
            <div className="import-left">
              <h3 className="import-title">AI evaluators</h3>
              <span className="import-sub">Keys, models, caps and order for marking written answers.</span>
            </div>
            <Link className="import-btn" href="/admin/evaluators">Manage</Link>
          </div>

          <div className="import card alert-card">
            <div className="import-left">
              <h3 className="import-title">Email alerts</h3>
              <span className="import-sub">
                Sends one test email from the live app to your own address, {me.email}.
              </span>
            </div>
            <button className="import-btn" type="button" disabled={alertBusy} onClick={sendTestAlert}>
              {alertBusy ? 'Sending…' : 'Send test alert'}
            </button>
            <div className="alert-reports" aria-live="polite">
              {alertError && (
                <AlertReportView title="This press" report={{ tone: 'bad', headline: 'Not sent', detail: alertError, facts: [] }} />
              )}
              {alertSent && <AlertReportView title="This press" report={sentReport(alertSent)} />}
              {scheduledError !== null && (
                <AlertReportView title="Scheduled test" report={scheduledReadFailedReport(scheduledError, scheduled)} />
              )}
              {scheduledError === null && scheduled && (
                <AlertReportView title="Scheduled test" report={scheduledReport(scheduled)} />
              )}
            </div>
          </div>

          <div className="shead">
            <h2>Sets</h2>
          </div>
          {!sets && !error && <p className="mc">Loading…</p>}
          {sets && sets.length === 0 && <p className="mc">No sets yet.</p>}
          {sets && sets.length > 0 && (
            <div className="table-scroll">
              <table className="table">
                <thead>
                  <tr>
                    <th className="mc">Name</th>
                    <th className="mc">Topic</th>
                    <th className="mc">Status</th>
                    <th className="mc num">Questions</th>
                    <th className="mc num">Attempts</th>
                    <th className="mc">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {sets.map((s) => (
                    <tr key={s.id}>
                      <td>{s.name}</td>
                      <td>{s.topic}</td>
                      <td className="mc">
                        {s.status}
                        {s.visibility === 'private' && <span className="vis-private">private</span>}
                      </td>
                      <td className="num">{s.question_count}</td>
                      <td className="num">{s.attempt_count}</td>
                      <td>
                        <div className="actions">
                          {s.status !== 'published' && (
                            <button className="iconbtn" disabled={busy} title="Publish" aria-label={`Publish ${s.name}`}
                                    onClick={() => act(() => adminSetStatus(s.id, 'publish'))}>
                              {Icons.publish}
                            </button>
                          )}
                          {s.status === 'published' && (
                            <button className="iconbtn" disabled={busy} title="Archive" aria-label={`Archive ${s.name}`}
                                    onClick={() => act(() => adminSetStatus(s.id, 'archive'))}>
                              {Icons.archive}
                            </button>
                          )}
                          <button className="iconbtn" disabled={busy}
                                  title={s.visibility === 'public' ? 'Public: anyone can view it — make private' : 'Private: only admins can see it — make public'}
                                  aria-label={s.visibility === 'public' ? `Make ${s.name} private` : `Make ${s.name} public`}
                                  aria-pressed={s.visibility === 'private'}
                                  onClick={() => act(() => adminSetVisibility(s.id, s.visibility === 'public' ? 'private' : 'public'))}>
                            {s.visibility === 'public' ? Icons.public : Icons.private}
                          </button>
                          <button className="iconbtn" disabled={busy} title="Clone" aria-label={`Clone ${s.name}`}
                                  onClick={() => act(() => adminClone(s.id))}>
                            {Icons.clone}
                          </button>
                          <Link className="iconbtn" href={`/admin/edit?id=${s.id}`} title="Edit" aria-label={`Edit ${s.name}`}>
                            {Icons.edit}
                          </Link>
                          <button className="iconbtn danger" disabled={busy} title="Delete forever" aria-label={`Delete ${s.name} forever`}
                                  onClick={() => remove(s.id, s.name)}>
                            {Icons.trash}
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
  );
}
