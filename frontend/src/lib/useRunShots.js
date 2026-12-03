import { useEffect, useState } from 'react';
import { getArtifact, getTestExecution } from '../services/api';

/** "failed", "healed" or "passed": what a run's test shows the user. */
export function testKind(test) {
  if (test.healed || test.status === 'HEALED') return 'healed';
  if (['FAILED', 'ERROR'].includes(test.status)) return 'failed';
  return 'passed';
}

const RANK = { failed: 0, healed: 1, passed: 2 };

/**
 * The tests worth looking at first: failures, then heals, then passes, at
 * most `limit`.  Tests with the same result on the same page would show the
 * same screenshot, so each such group gets one entry and a count of the rest.
 */
export function orderTests(tests, limit) {
  const groups = new Map();
  (tests || [])
    .filter((t) => t.execution_id)
    .map((t, i) => ({ t, i }))
    .sort((a, b) => RANK[testKind(a.t)] - RANK[testKind(b.t)] || a.i - b.i)
    .forEach(({ t }) => {
      const key = `${testKind(t)}|${t.page || ''}`;
      if (groups.has(key)) groups.get(key).more += 1;
      else groups.set(key, { test: t, more: 0 });
    });
  return [...groups.values()].slice(0, limit);
}

/**
 * Screenshots of a run's tests (real artifacts, sent with the sign-in token),
 * failures first.  Each shot carries its test and, for a heal, what changed.
 */
export default function useRunShots(run, limit = 4) {
  const [shots, setShots] = useState([]);
  const key = run ? `${run.id}:${(run.tests || []).length}:${run.status}:${limit}` : '';
  useEffect(() => {
    let alive = true;
    const urls = [];
    async function load() {
      const found = [];
      for (const { test, more } of orderTests(run.tests, limit)) {
        const id = test.execution_id;
        try {
          const ex = await getTestExecution(id);
          const steps = ex.steps || [];
          const healedStep = steps.find((s) => s.healing?.selected_locator);
          // A heal is shown where it happened; anything else at its last screenshot (a failure stops there)
          const step = (healedStep?.screenshot && healedStep) || [...steps].reverse().find((s) => s.screenshot);
          if (!step) continue;
          const url = URL.createObjectURL(await getArtifact(id, step.screenshot));
          urls.push(url);
          found.push({ url, label: test.name || `Test ${id}`, test, more, healing: healedStep?.healing || null });
        } catch {
          // an expired artifact is simply not shown
        }
      }
      if (alive) setShots(found);
    }
    if (run) load(); else setShots([]);
    return () => {
      alive = false;
      urls.forEach((u) => URL.revokeObjectURL(u));
    };
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
  return shots;
}
