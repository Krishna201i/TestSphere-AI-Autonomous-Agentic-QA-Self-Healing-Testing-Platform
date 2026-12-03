import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Download, FileJson } from 'lucide-react';
import { getPipelineRuns } from '../services/api';
import { formatDuration, resultLabel, testDetail, timeAgo, toDate } from '../lib/derive';
import usePersistentState from '../lib/usePersistentState';
import { usePaged } from '../lib/usePaged';
import Pager from './Pager';

const PERIODS = [['7', 'Last 7 days'], ['30', 'Last 30 days'], ['all', 'All time']];
const FINISHED = ['passed', 'failed'];
// Result colors (validated: lightness band, CVD separation; legend + table carry identity too)
const RESULT_SERIES = [
  { key: 'passed', label: 'Passed' },
  { key: 'healed', label: 'Self-healed' },
  { key: 'failed', label: 'Failed' },
];

function useWidth() {
  const ref = useRef(null);
  const [width, setWidth] = useState(640);
  useLayoutEffect(() => {
    if (!ref.current) return undefined;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.max(280, Math.round(entry.contentRect.width))));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, width];
}

const pctText = (v) => (v == null ? '—' : `${Math.round(v * 100)}%`);
const runLabel = (r) => `#${r.id}`;

/** Single-series pass-rate line with a crosshair tooltip. */
function PassRateChart({ runs }) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState(null);
  const height = 210;
  const pad = { l: 40, r: 44, t: 14, b: 26 };
  const w = width - pad.l - pad.r;
  const h = height - pad.t - pad.b;
  const pts = runs.map((r, i) => ({
    run: r,
    rate: r.summary.total ? r.summary.passed / r.summary.total : 0,
    x: pad.l + (runs.length === 1 ? w / 2 : (i / (runs.length - 1)) * w),
  })).map((p) => ({ ...p, y: pad.t + (1 - p.rate) * h }));
  const path = pts.map((p, i) => `${i ? 'L' : 'M'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
  const last = pts[pts.length - 1];

  function onMove(e) {
    const box = e.currentTarget.getBoundingClientRect();
    const x = e.clientX - box.left;
    let best = null;
    for (const p of pts) if (!best || Math.abs(p.x - x) < Math.abs(best.x - x)) best = p;
    setHover(best);
  }

  return (
    <div className="chart" ref={ref}>
      <svg width={width} height={height} role="img" aria-label="Pass rate per pipeline run"
        onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
        {[0, 0.5, 1].map((t) => {
          const y = pad.t + (1 - t) * h;
          return (
            <g key={t}>
              <line x1={pad.l} x2={width - pad.r} y1={y} y2={y} className="chart-grid" />
              <text x={pad.l - 8} y={y + 4} textAnchor="end" className="chart-tick">{t * 100}%</text>
            </g>
          );
        })}
        {pts.length > 0 && <path d={`${path} L${last.x},${pad.t + h} L${pts[0].x},${pad.t + h} Z`} className="area-pass" />}
        <path d={path} className="line-pass" />
        {hover && <line x1={hover.x} x2={hover.x} y1={pad.t} y2={pad.t + h} className="chart-crosshair" />}
        {(hover ? [hover] : last ? [last] : []).map((p) => (
          <circle key={p.run.id} cx={p.x} cy={p.y} r="5" className="dot-pass" />
        ))}
        {last && !hover && <text x={last.x + 9} y={last.y + 4} className="chart-label">{pctText(last.rate)}</text>}
        {pts.length > 0 && (
          <>
            <text x={pts[0].x} y={height - 6} textAnchor="start" className="chart-tick">{runLabel(pts[0].run)}</text>
            {pts.length > 1 && <text x={last.x} y={height - 6} textAnchor="end" className="chart-tick">{runLabel(last.run)}</text>}
          </>
        )}
      </svg>
      {hover && (
        <div className="chart-tip" style={{ left: Math.min(hover.x + 12, width - 190), top: 8 }}>
          <b>Run {runLabel(hover.run)}</b> · {hover.run.project_name}
          <div>{pctText(hover.rate)} passed ({hover.run.summary.passed}/{hover.run.summary.total})</div>
          <div className="muted">{toDate(hover.run.finished_at).toLocaleString()}</div>
        </div>
      )}
    </div>
  );
}

/** Stacked columns per run: passed / healed / failed, 2px surface gaps, rounded caps. */
function ResultsChart({ runs }) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState(null);
  const height = 210;
  const pad = { l: 34, r: 10, t: 14, b: 26 };
  const w = width - pad.l - pad.r;
  const h = height - pad.t - pad.b;
  const max = Math.max(1, ...runs.map((r) => r.summary.total));
  const step = w / Math.max(runs.length, 1);
  const barW = Math.min(24, Math.max(4, step * 0.6));
  const scale = (n) => (n / max) * h;
  const ticks = [0, Math.ceil(max / 2), max].filter((v, i, a) => a.indexOf(v) === i);

  const columns = runs.map((r, i) => {
    const healed = r.summary.healed || 0;
    const values = { passed: Math.max(0, r.summary.passed - healed), healed, failed: r.summary.failed };
    const x = pad.l + step * i + (step - barW) / 2;
    let y = pad.t + h;
    const segs = [];
    RESULT_SERIES.forEach((s) => {
      const v = values[s.key];
      if (!v) return;
      const sh = scale(v);
      segs.push({ key: s.key, y: y - sh, h: sh });
      y -= sh;
    });
    return { run: r, x, values, segs };
  });

  return (
    <div className="chart" ref={ref}>
      <div className="chart-legend">
        {RESULT_SERIES.map((s) => <span key={s.key}><i className={`swatch series-${s.key}`} />{s.label}</span>)}
      </div>
      <svg width={width} height={height} role="img" aria-label="Test results per pipeline run" onMouseLeave={() => setHover(null)}>
        {ticks.map((t) => {
          const y = pad.t + h - scale(t);
          return (
            <g key={t}>
              <line x1={pad.l} x2={width - pad.r} y1={y} y2={y} className="chart-grid" />
              <text x={pad.l - 8} y={y + 4} textAnchor="end" className="chart-tick">{t}</text>
            </g>
          );
        })}
        {columns.map((c) => (
          <g key={c.run.id} onMouseEnter={() => setHover(c)}>
            <rect x={c.x - (step - barW) / 2} y={pad.t} width={step} height={h} fill="transparent" />
            {c.segs.map((s, idx) => {
              const gap = idx > 0 ? 2 : 0; // surface gap between stacked segments
              const top = idx === c.segs.length - 1;
              const r = top ? Math.min(4, barW / 2, s.h) : 0;
              const y0 = s.y;
              const y1 = s.y + s.h - gap;
              if (y1 - y0 <= 0) return null;
              const d = `M${c.x},${y1} L${c.x},${y0 + r} Q${c.x},${y0} ${c.x + r},${y0} L${c.x + barW - r},${y0} Q${c.x + barW},${y0} ${c.x + barW},${y0 + r} L${c.x + barW},${y1} Z`;
              return <path key={s.key} d={d} className={`series-${s.key}`} opacity={hover && hover.run.id !== c.run.id ? 0.45 : 1} />;
            })}
          </g>
        ))}
        {columns.length > 0 && (
          <>
            <text x={columns[0].x} y={height - 6} className="chart-tick">{runLabel(columns[0].run)}</text>
            {columns.length > 1 && <text x={columns[columns.length - 1].x + barW} y={height - 6} textAnchor="end" className="chart-tick">{runLabel(columns[columns.length - 1].run)}</text>}
          </>
        )}
      </svg>
      {hover && (
        <div className="chart-tip" style={{ left: Math.min(hover.x + barW + 8, width - 190), top: 30 }}>
          <b>Run {runLabel(hover.run)}</b> · {hover.run.project_name}
          {RESULT_SERIES.map((s) => (
            <div key={s.key}><i className={`swatch series-${s.key}`} />{s.label}: {hover.values[s.key]}</div>
          ))}
        </div>
      )}
    </div>
  );
}

function download(name, type, text) {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([text], { type }));
  a.download = name;
  a.click();
  URL.revokeObjectURL(a.href);
}

const csvCell = (v) => `"${String(v ?? '').replace(/"/g, '""')}"`;


/**
 * How runs went over time, for the Runs page: totals, pass rate and results
 * per run, and what got worse between runs.  Reads up to 200 runs, more than
 * the live list holds, so a month of runs adds up right.
 */
export default function RunTrends({ projectId = '' }) {
  const [runs, setRuns] = useState(null);
  const [error, setError] = useState(null);
  const [period, setPeriod] = usePersistentState('reports.period', '30');

  useEffect(() => {
    getPipelineRuns(200).then(setRuns).catch((err) => setError(err.message));
  }, []);

  const data = useMemo(() => {
    const since = period === 'all' ? 0 : Date.now() - Number(period) * 86400000;
    const inScope = (runs || [])
      .filter((r) => !projectId || String(r.project_id) === String(projectId))
      .filter((r) => toDate(r.finished_at || r.started_at || r.created_at).getTime() >= since);
    const finished = inScope.filter((r) => FINISHED.includes(r.status) && r.summary).sort((a, b) => a.id - b.id);
    const totals = finished.reduce((t, r) => ({
      total: t.total + r.summary.total, passed: t.passed + r.summary.passed,
      failed: t.failed + r.summary.failed, healed: t.healed + (r.summary.healed || 0),
    }), { total: 0, passed: 0, failed: 0, healed: 0 });
    const regressions = inScope.flatMap((r) => (r.regressions || []).map((g) => ({ ...g, run: r })))
      .sort((a, b) => b.run.id - a.run.id);
    const results = inScope.flatMap((r) => (r.tests || []).map((t) => ({ ...t, run: r })))
      .sort((a, b) => b.run.id - a.run.id || a.execution_id - b.execution_id);
    return { inScope, finished, totals, regressions, results };
  }, [runs, projectId, period]);
  const regressionPage = usePaged(data.regressions, 10);
  const stamp = () => new Date().toISOString().slice(0, 10);

  function exportJson() {
    download(`testsphere-runs-${stamp()}.json`, 'application/json', JSON.stringify({
      generated_at: new Date().toISOString(), period: PERIODS.find(([v]) => v === period)[1], totals: data.totals,
      runs: data.inScope, regressions: data.regressions.map(({ run, ...g }) => ({ ...g, run_id: run.id, project: run.project_name })),
    }, null, 2));
  }

  function exportCsv() {
    const rows = [['run', 'project', 'trigger', 'finished_at', 'test', 'category', 'result', 'details', 'duration', 'execution_id']];
    data.results.forEach((t) => rows.push([t.run.id, t.run.project_name, t.run.trigger, t.run.finished_at, t.name, t.category,
      resultLabel(t), testDetail(t).text, formatDuration(t.duration_ms) || '', t.execution_id]));
    download(`testsphere-results-${stamp()}.csv`, 'text/csv', rows.map((r) => r.map(csvCell).join(',')).join('\n'));
  }

  if (error) return <div className="alert-banner inline" role="alert">{error}</div>;
  if (runs === null) return <div className="empty" role="status">Loading trends…</div>;
  return (
    <section className="card" aria-labelledby="trends-title">
      <div className="card-head">
        <h3 id="trends-title">How runs went</h3>
        <div className="row">
          <div className="tabs" role="tablist" aria-label="Period">
            {PERIODS.map(([v, l]) => (
              <button key={v} type="button" role="tab" aria-selected={period === v} className={`tab ${period === v ? 'active' : ''}`} onClick={() => setPeriod(v)}>{l}</button>
            ))}
          </div>
          <button type="button" className="btn btn-sm" onClick={exportCsv} disabled={!data.results.length}><Download size={14} /> CSV</button>
          <button type="button" className="btn btn-sm" onClick={exportJson} disabled={!data.inScope.length}><FileJson size={14} /> JSON</button>
        </div>
      </div>
      <div className="stat-tiles">
        <div className="stat-tile"><div className="v">{pctText(data.totals.total ? data.totals.passed / data.totals.total : null)}</div><div className="l">Pass rate</div></div>
        <div className="stat-tile"><div className="v">{data.finished.length}</div><div className="l">Completed runs</div></div>
        <div className="stat-tile"><div className="v">{data.totals.total}</div><div className="l">Tests executed</div></div>
        <div className="stat-tile"><div className="v">{data.totals.healed}</div><div className="l">Self-healed</div></div>
        <div className="stat-tile"><div className="v">{data.regressions.length}</div><div className="l">Regressions</div></div>
      </div>
      {data.finished.length > 0 && (
        <div className="grid-2">
          <div className="min-w-0">
            <h4 className="section-title">Pass rate per run</h4>
            <PassRateChart runs={data.finished.slice(-40)} />
          </div>
          <div className="min-w-0">
            <h4 className="section-title">Results per run</h4>
            <ResultsChart runs={data.finished.slice(-40)} />
          </div>
        </div>
      )}
      {data.regressions.length > 0 && (
        <div>
          <h4 className="section-title">What got worse between runs</h4>
          <ul className="timeline">
            {regressionPage.items.map((g) => (
              <li key={`${g.run.id}-${g.kind}-${g.name}`}>
                <span className="when"><a href={`#/runs/${g.run.id}`}>Run #{g.run.id}</a><br />{timeAgo(g.run.finished_at)}</span>
                <span className="mark error" />
                <span className="cell-wrap"><span className="kind">{g.kind}, {g.run.project_name}</span>{g.name}: {g.was} → <b>{g.now}</b>{g.error ? <div className="small muted">{g.error.split('\n')[0]}</div> : null}</span>
              </li>
            ))}
          </ul>
          <Pager paged={regressionPage} label="regressions" />
        </div>
      )}
    </section>
  );
}
