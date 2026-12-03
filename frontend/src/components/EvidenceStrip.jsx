import React from 'react';
import useRunShots, { testKind } from '../lib/useRunShots';
import { ResultWord } from './Verdict';

const LABEL = { failed: 'FAILED', healed: 'HEALED', passed: 'PASSED' };

/** "Login works · /" → "Login works": the page is shown on its own line. */
const nameOf = (test) => (test.page && test.name?.endsWith(` · ${test.page}`) ? test.name.slice(0, -` · ${test.page}`.length) : test.name);

/**
 * What TestSphere saw: the user's own pages, as screenshots from the run,
 * failures first.  A heal shows the selector that broke and the one that
 * replaced it.  Each shot opens its test in the run.
 */
export default function EvidenceStrip({ run, limit = 6 }) {
  const shots = useRunShots(run, limit);
  if (!run || shots.length === 0) return null;
  return (
    <section className="card evidence" aria-labelledby="evidence-title">
      <div className="card-head">
        <h3 id="evidence-title">What TestSphere saw</h3>
        <a className="small" href={`#/runs/${run.id}`}>
          {run.summary?.total ? `All ${run.summary.total} tests` : 'All tests'}
        </a>
      </div>
      <ul className="evidence-grid">
        {shots.map(({ url, test, more, healing }) => {
          const kind = testKind(test);
          const name = nameOf(test);
          return (
            <li key={url} className={`evidence-item ${kind}`}>
              <a className="evidence-shot" href={`#/runs/${run.id}/${test.execution_id}`}>
                <img src={url} alt={`Screenshot: ${name}`} loading="lazy" decoding="async" />
              </a>
              <p className="evidence-cap">
                <ResultWord label={LABEL[kind]} /> {name}
              </p>
              {kind === 'healed' && healing && (
                <p className="evidence-heal mono">
                  <del>{healing.original_locator}</del> <span aria-hidden="true">→</span>
                  <span className="visually-hidden">replaced by</span> <ins>{healing.selected_locator}</ins>
                </p>
              )}
              {kind === 'failed' && test.diagnosis?.label && <p className="evidence-why">{test.diagnosis.label}</p>}
              {(test.page || more > 0) && (
                <p className="evidence-page">
                  {test.page && <span className="mono">{test.page}</span>}
                  {more > 0 && ` and ${more} more ${kind} ${more === 1 ? 'test' : 'tests'} on this page`}
                </p>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
