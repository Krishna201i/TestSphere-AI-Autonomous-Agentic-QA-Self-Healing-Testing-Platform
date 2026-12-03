import React, { useState } from 'react';
import { useWorkspace } from '../state/Workspace';
import { retestStats, timeAgo } from '../lib/derive';
import Deployments from '../components/Deployments';

export default function ValidationEngine({ onNavigate }) {
  const { findings, retests, retest, retesting } = useWorkspace();
  const rt = retestStats(retests);
  // Approved fixes are listed before their first retest, so they can get one
  const approvedOrTested = findings.filter((f) => f.approved_by || retests[f.key]);
  const untested = approvedOrTested.filter((f) => !retests[f.key]).length;
  const [retestErrors, setRetestErrors] = useState({});

  function onRetest(f) {
    setRetestErrors((prev) => ({ ...prev, [f.key]: null }));
    retest(f).catch((err) => setRetestErrors((prev) => ({ ...prev, [f.key]: err.message })));
  }

  return (
    <>
      <div>
        <p className="run-headline">
          {approvedOrTested.length === 0 ? 'No approved fixes to retest yet'
            : untested ? <span className="warn-text">{untested} approved {untested === 1 ? 'fix' : 'fixes'} not retested yet</span>
              : <span className="ok-text">{rt.pass} of {rt.total} retested {rt.total === 1 ? 'fix' : 'fixes'} verified</span>}
        </p>
        <p className="run-meta">A fix counts only once the check that found it passes again. Deploys are checked the same way: health and smoke tests after each one, with a rollback if they fail.</p>
      </div>

      <section className="card">
        <div className="card-head"><h3>Retests</h3><span className="muted small">{rt.total}</span></div>
        {approvedOrTested.length === 0 ? (
          <div className="empty">
            Approve a fix, apply it on your site, then retest it here.
            <button type="button" className="btn btn-sm" onClick={() => onNavigate('remediation')}>Open fixes</button>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Finding</th><th>Result</th><th>When</th><th /></tr></thead>
              <tbody>
                {approvedOrTested.map((f) => (
                  <tr key={f.key}>
                    <td className="cell-wrap">{f.title}<div className="mono small muted">{f.check_id} · {f.component}</div></td>
                    <td>
                      {retests[f.key]
                        ? <span className={`status ${retests[f.key].result}`}>{retests[f.key].result}</span>
                        : <span className="muted small">not retested yet</span>}
                    </td>
                    <td className="small muted">{retests[f.key] ? timeAgo(retests[f.key].at) : `approved ${timeAgo(f.approved_at)}`}</td>
                    <td className="text-right">
                      <button type="button" className="btn btn-sm" disabled={retesting === f.key} onClick={() => onRetest(f)}>
                        {retesting === f.key ? 'Retesting…' : 'Retest'}
                      </button>
                      {retestErrors[f.key] && <div className="bad-text small cell-wrap" role="alert">{retestErrors[f.key]}</div>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <Deployments onNavigate={onNavigate} />
    </>
  );
}
