import React, { useState } from 'react';
import { useWorkspace } from '../state/Workspace';
import { ApprovalControls, DiffView } from '../components/RemediationCard';
import FixPatchCard from '../components/FixPatch';
import { selectableRow } from '../lib/a11y';
import Pager from '../components/Pager';
import { usePaged } from '../lib/usePaged';

function proposalState(f, approvals, retests) {
  if (retests[f.key]?.result === 'pass') return ['resolved', 'Resolved'];
  if (approvals[f.key]) return ['HEALED', 'Approved'];
  if (f.remediation?.kind === 'manual') return ['PENDING', 'Manual'];
  return ['open', 'Awaiting approval'];
}

function Snippets({ snippets }) {
  const names = Object.keys(snippets || {});
  const [tab, setTab] = useState(names[0]);
  if (!names.length) return null;
  const current = snippets[tab] ? tab : names[0];
  return (
    <div className="subbox stack">
      <div className="approve-row">
        <span className="title">Apply on the target</span>
        <div className="tabs">
          {names.map((n) => (
            <button key={n} type="button" className={`tab ${n === current ? 'active' : ''}`} onClick={() => setTab(n)}>{n}</button>
          ))}
        </div>
      </div>
      <pre className="code" tabIndex={0} aria-label={`${current} configuration`}>{snippets[current]}</pre>
    </div>
  );
}

export default function RemediationBridge({ onNavigate }) {
  const { lastScan, selectedKey, setSelectedKey, approvals, retests } = useWorkspace();
  const findings = lastScan?.findings || [];
  const selected = findings.find((f) => f.key === selectedKey) || findings.find((f) => f.remediation?.kind === 'header') || findings[0];
  const proposalPage = usePaged(findings, 10);
  const waiting = findings.filter((f) => proposalState(f, approvals, retests)[1] === 'Awaiting approval').length;

  return (
    <>
      {lastScan && (
        <div>
          <p className="run-headline">
            {waiting ? <span className="warn-text">{waiting} {waiting === 1 ? 'fix needs' : 'fixes need'} your approval</span> : 'No fixes waiting for approval'}
          </p>
          <p className="run-meta">Each fix is built from what the site actually returned. Nothing changes without your approval, and nothing counts as fixed until the check that found it passes a retest.</p>
        </div>
      )}

      {!lastScan ? (
        <section className="card">
          <div className="empty">
            <span className="empty-title">No findings to fix yet</span>
            Fix proposals appear after a security scan.
            <button type="button" className="btn btn-sm" onClick={() => onNavigate('attacker')}>Run a scan</button>
          </div>
        </section>
      ) : (
        <div className="grid-side-main">
          <section className="card">
            <div className="card-head"><h3>Fixes</h3><span className="muted small">{findings.length}</span></div>
            <div className="table-wrap">
              <table className="table">
                <tbody>
                  {proposalPage.items.map((f) => {
                    const [cls, label] = proposalState(f, approvals, retests);
                    return (
                      <tr key={f.key} className={`selectable ${selected?.key === f.key ? 'selected' : ''}`} {...selectableRow(() => setSelectedKey(f.key), selected?.key === f.key)}>
                        <td><span className={`sev ${f.severity}`}>{f.severity}</span></td>
                        <td className="cell-wrap">{f.title}<div className="mono small muted">{f.check_id}</div></td>
                        <td><span className={`status ${cls}`}>{label}</span></td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <Pager paged={proposalPage} label="proposals" />
          </section>

          {selected && (
            <section className="card">
              <div className="card-head">
                <h3>{selected.title}</h3>
                <span className={`sev ${selected.severity}`}>{selected.severity}</span>
              </div>
              {selected.remediation?.kind === 'header' ? (
                <>
                  <div className="subbox flush">
                    <div className="approval-head">Nothing changes on your site until you approve this fix for {selected.check_id}.</div>
                    <DiffView diff={selected.remediation.diff} />
                  </div>
                  <Snippets snippets={selected.remediation.snippets} />
                  <ApprovalControls finding={selected} />
                </>
              ) : (
                <div className="subbox">
                  <h4>Manual change required</h4>
                  <p className="m-0">{selected.remediation?.summary || selected.recommendation}</p>
                  <p className="hint">This needs a change in your code or infrastructure. Header, CORS and cookie fixes can be made for you as a patch or pull request in <b>Fix patch for your code</b> below; make anything else by hand. Retest after the change:</p>
                  <ApprovalControls finding={selected} />
                </div>
              )}
            </section>
          )}
        </div>
      )}

      {lastScan && <FixPatchCard targetUrl={lastScan.url} />}
    </>
  );
}
