import React from 'react';

/** A test result as a reviewer marks it: a sign and a word, in the pen of the result. */
const RESULT = {
  PASSED: ['passed', '✓', 'Passed'],
  FAILED: ['failed', '✕', 'Failed'],
  ERROR: ['failed', '✕', 'Error'],
  HEALED: ['healed', '↺', 'Healed'],
  FLAKY: ['flaky', '~', 'Flaky'],
};

export function ResultWord({ label, title }) {
  const [kind, sign, word] = RESULT[label] || ['neutral', '', label ? label[0] + label.slice(1).toLowerCase() : ''];
  return (
    <span className={`verdict-word ${kind}`} title={title}>
      {sign && <span aria-hidden="true">{sign} </span>}{word}
    </span>
  );
}

/**
 * A finished run's verdict as a sentence, each part in its pen:
 * "5 of 49 tests failed, 1 healed".  Null while it is still running.
 */
export function RunHeadline({ run }) {
  const s = run?.summary;
  if (!run || ['queued', 'running'].includes(run.status)) return null;
  const healed = s?.healed ? <>, <span className="healed-text nowrap">{s.healed} healed</span></> : null;
  if (run.status === 'passed') {
    if (!s) return 'Passed';
    // A run passes with quarantined failures too: "All" only when every test passed
    const passed = s.passed === s.total ? `All ${s.total} tests passed` : `${s.passed} of ${s.total} tests passed`;
    return <><span className="ok-text">{passed}</span>{healed}</>;
  }
  if (run.status === 'failed') return s ? <><span className="bad-text">{s.failed} of {s.total} tests failed</span>{healed}</> : 'The run failed';
  return run.error || run.status;
}
