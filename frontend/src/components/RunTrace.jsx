import React from 'react';

const WORDS = {
  done: 'done', failed: 'failed', running: 'running', skipped: 'skipped', pending: 'not started',
};

/**
 * A run as one track, read left to right: a node per step.  A failed step
 * drops below the line; when the run healed tests, a violet arc bypasses the
 * failure from "Run the tests" to the heal step.
 */
export default function RunTrace({ steps, run }) {
  const stages = Object.fromEntries((run?.stages || []).map((s) => [s.key, s]));
  const status = (key) => stages[key]?.status || 'pending';
  const healed = (run?.summary?.healed || 0) > 0;
  const lastDone = steps.reduce((last, s, i) => (['done', 'failed', 'skipped'].includes(status(s.key)) ? i : last), -1);
  const fill = steps.length > 1 ? Math.max(lastDone, 0) / (steps.length - 1) : 0;

  return (
    <div className="trace-wrap" style={{ '--steps': steps.length }}>
      <div className="trace-track" aria-hidden="true"><span className="trace-fill" style={{ width: `${fill * 100}%` }} /></div>
      <ol className="trace" aria-label="Run trace">
        {steps.map((step) => {
          const s = status(step.key);
          const arc = healed && step.key === 'execute';
          return (
            <li key={step.key} className={`trace-node ${s}${arc ? ' healed' : ''}`}>
              <span className="trace-dot" aria-hidden="true" />
              <span className="trace-label">
                {step.short || step.title}
                <span className="visually-hidden">: {WORDS[s] || s}{arc ? `, ${run.summary.healed} healed` : ''}</span>
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
