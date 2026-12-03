import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Check, X } from 'lucide-react';
import { getHeals, reviewHeal } from '../services/api';
import { plural, pct, timeAgo } from '../lib/derive';
import { usePaged } from '../lib/usePaged';
import Pager from '../components/Pager';
import { Screenshot } from './RunDetail';
import { useWorkspace } from '../state/Workspace';

const FILTERS = [['pending', 'To review'], ['approved', 'Approved'], ['rejected', 'Rejected'], ['all', 'All']];
const COUNT = { pending: 'pending', approved: 'approved', rejected: 'rejected', all: 'total' };
const STRATEGY = { ai_healer: 'the AI healer', fingerprint: 'its fingerprint', fallback: 'a learned fallback', engine: 'the engine' };

const decisionOf = (h) => h.review?.decision || 'pending';
// "fallback[1]" is the first learned fallback: people need only the kind
const strategyOf = (h) => {
  const kind = String(h.strategy || '').replace(/\[\d+\]$/, '');
  return STRATEGY[kind] || kind;
};

/** "1 heal to review" or "All 4 heals reviewed": what the page asks of you. */
function Headline({ data }) {
  if (!data) return null;
  if (data.pending) return <span className="healed-text">{plural(data.pending, 'heal')} to review</span>;
  if (data.total) return <>All {plural(data.total, 'heal')} reviewed</>;
  return 'Nothing has needed healing yet';
}

export default function SelfHealing() {
  const { setHealsToReview } = useWorkspace();
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [filter, setFilter] = useState('pending');
  const [busy, setBusy] = useState(null);

  const load = useCallback(() => {
    getHeals().then((d) => {
      setData(d);
      setHealsToReview?.(d?.pending || 0); // approving the last heal clears the top bar's count at once
    }).catch((err) => setError(err.message));
  }, [setHealsToReview]);
  useEffect(load, [load]);

  const heals = useMemo(() => (data?.heals || []).filter((h) => filter === 'all' || decisionOf(h) === filter), [data, filter]);
  const paged = usePaged(heals, 10);

  async function review(h, decision) {
    setBusy(h.key);
    setError(null);
    try {
      await reviewHeal(h.execution_id, h.original, decision);
      load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="page">
      <div className="page-title">
        <div>
          <h1>Self-Healing</h1>
          <p>Every step that broke because a page changed, and how TestSphere repaired it. Approve a heal to keep it in the test; reject one that
            reached the wrong element, and that step stops healing until you update it, so it can never pass on the wrong element.</p>
        </div>
      </div>

      {data && (
        <div>
          <p className="run-headline"><Headline data={data} /></p>
          {data.total > 0 && <p className="run-meta">{plural(data.total, 'heal')} in all: {data.approved} approved, {data.rejected} rejected.</p>}
        </div>
      )}

      <section className="card">
        <div className="tabs" role="tablist" aria-label="Filter heals">
          {FILTERS.map(([id, label]) => (
            <button key={id} type="button" role="tab" aria-selected={filter === id} className={`tab ${filter === id ? 'active' : ''}`}
              onClick={() => setFilter(id)}>{label}{data && <span className="tab-hint">{data[COUNT[id]]}</span>}</button>
          ))}
        </div>
        {error && <div className="alert-banner inline" role="alert">{error}</div>}
        {!data ? <div className="empty" role="status">Loading…</div> : heals.length === 0 ? (
          <div className="empty">
            <span className="empty-title">{data.total ? 'No heals match this filter' : 'No heals yet'}</span>
            {data.total ? <button type="button" className="btn btn-sm" onClick={() => setFilter('all')}>Show all heals</button>
              : 'When a page changes and a test step can no longer find its element, the repair shows up here for review.'}
          </div>
        ) : (
          <ul className="heal-list">
            {paged.items.map((h) => (
              <li key={h.key} className="heal-row">
                <div>
                  {h.screenshot ? <Screenshot executionId={h.execution_id} artifactKey={h.screenshot} alt={`Healed step of ${h.test_name}`} />
                    : <div className="shot-missing small muted">No screenshot: the AI healer repaired this one after the run</div>}
                </div>
                <div className="heal-body">
                  <h3>{h.test_name || `Test ${h.test_case_id}`}</h3>
                  {h.step && <p>{h.step}</p>}
                  <p className="heal-diff">
                    <code className="heal-old">{h.original}</code>
                    <span aria-hidden="true">→</span><span className="visually-hidden">replaced by</span>
                    <code className="heal-new">{h.selected}</code>
                  </p>
                  <p className="small muted">
                    Found by {strategyOf(h)}, confidence {pct(h.confidence, 0)}.{h.written_back && ' Written into the test.'}
                    {' '}{timeAgo(h.at)}, execution {h.execution_id}.
                  </p>
                  {h.review && (
                    <p className={`small strong ${h.review.decision === 'approved' ? 'ok-text' : 'bad-text'}`}>
                      {h.review.decision === 'approved' ? 'Approved' : 'Rejected'} by {h.review.by}, {timeAgo(h.review.at)}
                    </p>
                  )}
                  <div className="row">
                    {decisionOf(h) !== 'approved' && (
                      <button type="button" className="btn btn-sm" disabled={busy === h.key} onClick={() => review(h, 'approve')}
                        aria-label={`Approve heal of ${h.original}`}><Check size={14} /> Approve</button>
                    )}
                    {decisionOf(h) !== 'rejected' && (
                      <button type="button" className="btn btn-sm btn-danger" disabled={busy === h.key} onClick={() => review(h, 'reject')}
                        aria-label={`Reject heal of ${h.original}`}><X size={14} /> Reject</button>
                    )}
                  </div>
                </div>
              </li>
            ))}
          </ul>
        )}
        <Pager paged={paged} label="heals" />
      </section>
    </div>
  );
}
