import { resultLabel } from '../lib/derive';
import { ResultWord } from './Verdict';

/** A test's result badge, with Flaky and Quarantined beside it. */
export function ResultBadges({ test }) {
  const label = resultLabel(test);
  return (
    <span className="row">
      <ResultWord label={label} />
      {test.flaky && <ResultWord label="FLAKY" />}
      {test.quarantined && <span className="pill gray">Quarantined</span>}
      {test.acceptance === 'verified' && (
        <span className="pill green" title="It failed when what it checks was removed from the page">Proven by a broken-page check</span>
      )}
      {test.acceptance === 'asserts_nothing' && (
        <span className="pill orange" title="It still passed with what it checks removed from the page">Checks nothing (broken-page check)</span>
      )}
    </span>
  );
}

/** Why a test failed: the analyzer's diagnosis and what to do next. */
export function Diagnosis({ diagnosis }) {
  if (!diagnosis) return null;
  return (
    <div className="diagnosis" role="note" aria-label="Why it failed">
      <div className="row">
        <span className="pill red">{diagnosis.label}</span>
        {diagnosis.confidence && <span className="muted small">{diagnosis.confidence} confidence</span>}
      </div>
      {diagnosis.explanation && <p className="m-0">{diagnosis.explanation}</p>}
      {(diagnosis.expected || diagnosis.actual) && (
        <dl className="kv small">
          {diagnosis.expected && <><dt>Expected</dt><dd><code>{diagnosis.expected}</code></dd></>}
          {diagnosis.actual && <><dt>Actual</dt><dd><code>{diagnosis.actual}</code></dd></>}
        </dl>
      )}
      <p className="m-0 small"><b>Next step:</b> {diagnosis.next_step}</p>
    </div>
  );
}

/** The run in plain sentences (written from its results, not by a model). */
export function RunSummary({ lines, className = '' }) {
  if (!lines?.length) return null;
  return (
    <div className={`run-summary ${className}`} aria-label="Run summary">
      {lines.map((line) => <p key={line} className={`m-0 ${line.startsWith('Verdict:') ? 'run-verdict' : ''}`}>{line}</p>)}
    </div>
  );
}
