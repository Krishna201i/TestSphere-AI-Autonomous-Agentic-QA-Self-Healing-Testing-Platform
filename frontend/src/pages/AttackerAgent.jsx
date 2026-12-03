import React, { useState } from 'react';
import { useWorkspace } from '../state/Workspace';
import { byTier, confidenceLabel, tierCounts, timeAgo, urlError } from '../lib/derive';
import FindingEvidence, { TierPill } from '../components/FindingEvidence';
import ActiveTargets from '../components/ActiveTargets';
import { selectableRow } from '../lib/a11y';
import Pager from '../components/Pager';
import { usePaged } from '../lib/usePaged';

export default function AttackerAgent({ onNavigate }) {
  const ws = useWorkspace();
  const { lastScan, scanning, runScan, selectedKey, setSelectedKey, retests } = ws;
  const [url, setUrl] = useState('');
  const [active, setActive] = useState(false);
  const [error, setError] = useState(null);
  const activeAvailable = Boolean(ws.system?.active_scan);

  // Proven first: the order a reader should act in
  const findings = byTier(lastScan?.findings);
  const tiers = tierCounts(findings);
  const selected = findings.find((f) => f.key === selectedKey) || findings[0] || null;
  const findingPage = usePaged(findings, 10);

  async function onScan(e) {
    e.preventDefault();
    setError(null);
    const target = url.trim() || lastScan?.url || '';  // empty field = rescan the last target
    const bad = urlError(target);
    if (bad) {
      setError(bad);
      return;
    }
    try {
      await runScan(target, active && activeAvailable);
    } catch (err) {
      setError(err.status === 403 && active
        ? `${err.message} Add and verify the site under Sites for active testing.`
        : err.message);
    }
  }

  const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  const where = lastScan ? (lastScan.final_url || lastScan.url).replace(/^https?:\/\//, '') : '';

  const scanForm = (
    <section className="card" aria-labelledby="scan-title">
      <div className="card-head"><h3 id="scan-title">{lastScan ? 'Scan again' : 'Scan a site'}</h3></div>
      <form className="form-row" onSubmit={onScan}>
        <label className="field wide">
          Site address
          <input className="input" value={url} onChange={(e) => setUrl(e.target.value)} placeholder={lastScan?.url || 'http://127.0.0.1:8000/'} />
        </label>
        <button className="btn btn-primary" type="submit" disabled={scanning}>
          {scanning ? 'Scanning…' : (active && activeAvailable ? 'Run active scan' : 'Run passive scan')}
        </button>
      </form>
      {activeAvailable && (
        <label className="check">
          <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} />
          Active scan: also send test attacks (reflected XSS, SQL injection, open redirect). Only for apps you own.
        </label>
      )}
      {ws.applications.length > 0 && (
        <div className="row small">
          <span className="muted">Your projects:</span>
          {ws.applications.slice(0, 6).map((a) => (
            <button key={a.id} type="button" className="chip" onClick={() => setUrl(a.base_url)}>{a.name}</button>
          ))}
        </div>
      )}
      {error && <div className="error-text">{error}</div>}
      <div className="hint">
        {ws.system?.passive_any_host
          ? <>A passive scan makes one normal page request and sends no attacks, so it works on any public site. Active scans
            run only on sites you own: add and verify them under <b>Sites for active testing</b> below.</>
          : <>In scope on this backend: <b>{ws.system?.scan_scope ? ws.system.scan_scope.join(', ') : 'unknown (backend offline or outdated)'}</b>.
            To scan another site you own, add it under <b>Sites for active testing</b> below.</>}
      </div>
    </section>
  );

  return (
    <>
      {!lastScan && scanForm}

      {lastScan && (
        <div>
          <p className="run-headline">
            {tiers.proven
              ? <span className="bad-text">{tiers.proven} proven {tiers.proven === 1 ? 'vulnerability' : 'vulnerabilities'}</span>
              : 'No proven vulnerabilities'}
            {tiers.unconfirmed > 0 && <>, <span className="warn-text">{tiers.unconfirmed} to check by hand</span></>}
          </p>
          <p className="run-meta">
            On <span className="mono">{where}</span>{lastScan.status_code ? ` (HTTP ${lastScan.status_code})` : ''}, scanned {timeAgo(lastScan.at)}.
            {tiers.hardening > 0 && <> {plural(tiers.hardening, 'hardening suggestion')}: missing defences, not counted as vulnerabilities.</>}
          </p>
        </div>
      )}

      {lastScan && (
        <section className="card" aria-labelledby="findings-title">
          <div className="card-head"><h3 id="findings-title">Findings</h3><span className="muted small">{findings.length}</span></div>
          {findings.length === 0 ? <div className="empty">The passive checks found nothing to fix.</div> : (
            <div className="table-wrap">
              <table className="table">
                <thead><tr><th>Finding</th><th>Severity</th><th>What it proves</th><th>Retest</th></tr></thead>
                <tbody>
                  {findingPage.items.map((f) => (
                    <tr key={f.key} className={`selectable ${selected?.key === f.key ? 'selected' : ''}`} {...selectableRow(() => setSelectedKey(f.key), selected?.key === f.key)}>
                      <td className="cell-wrap">{f.title}<div className="mono small muted">{f.check_id}</div></td>
                      <td><span className={`sev ${f.severity}`}>{f.severity}</span></td>
                      <td><TierPill finding={f} /></td>
                      <td>{retests[f.key] ? <span className={`status ${retests[f.key].result}`}>{retests[f.key].result}</span> : <span className="muted small">—</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <Pager paged={findingPage} label="findings" />
            </div>
          )}
        </section>
      )}

      {selected && (
        <section className="card">
          <div className="card-head">
            <h3>{selected.title}</h3>
            <span className="row"><TierPill finding={selected} /> <span className={`sev ${selected.severity}`}>{selected.severity}</span></span>
          </div>
          {selected.ai && (
            <div className="ai-note">
              <div className="ai-note-head"><span className="pill blue">AI triage</span>{selected.ai.summary}</div>
              {selected.ai.explanation && <p className="muted small">{selected.ai.explanation}</p>}
              {selected.ai.remediation && <p><b>Suggested fix:</b> {selected.ai.remediation}</p>}
            </div>
          )}
          <dl className="kv">
            <dt>Check</dt><dd className="mono">{selected.check_id}</dd>
            <dt>Component</dt><dd>{selected.component}</dd>
            <dt>Evidence</dt><dd>{selected.evidence.map((e, i) => <div key={i} className="mono small">{e}</div>)}</dd>
            <dt>Root cause</dt><dd>{selected.root_cause}</dd>
            <dt>Recommendation</dt><dd>{selected.recommendation}</dd>
            <dt>Confidence</dt>
            <dd>
              {Math.round(selected.confidence * 100)}%
              {confidenceLabel(selected) && (
                <span className={`pill ${confidenceLabel(selected).tone} ml-2`}>{confidenceLabel(selected).text}</span>
              )}
            </dd>
          </dl>
          <FindingEvidence finding={selected} />
          <div className="row">
            <button type="button" className="btn btn-primary" onClick={() => { setSelectedKey(selected.key); onNavigate('remediation'); }}>
              Open its fix
            </button>
          </div>
        </section>
      )}

      {lastScan?.response_headers?.length > 0 && (
        <section className="card">
          <div className="card-head"><h3>Observed response headers</h3><span className="muted small">sensitive values redacted</span></div>
          <div className="table-wrap">
            <table className="table">
              <tbody>
                {lastScan.response_headers.map(([k, v], i) => (
                  <tr key={i}><td className="mono small nowrap">{k}</td><td className="mono small cell-wrap">{v}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {lastScan && scanForm}

      <ActiveTargets onPick={(site) => {
        setUrl(`${site}/`);
        if (activeAvailable) setActive(true);
        document.getElementById('scan-title')?.scrollIntoView?.({ behavior: 'smooth' });
      }} />
    </>
  );
}
