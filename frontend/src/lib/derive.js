/**
 * Pure helpers turning workspace data into what the cards display.
 * Everything here is computed from real records — no placeholder numbers.
 */

export const SEVERITY_ORDER = ['critical', 'high', 'medium', 'low', 'info'];

// What a finding proves (security/findings.py tier_of): only proven ones count as vulnerabilities
const PROVEN_CHECKS = new Set(['SEC-SQLI-ERROR', 'SEC-OPEN-REDIRECT', 'SEC-EXPOSED-GIT', 'SEC-EXPOSED-ENV',
  'SEC-ERROR-DISCLOSURE', 'SEC-DIR-LISTING', 'SEC-CORS', 'SEC-FORM-PASSWORD']);
export const TIER_ORDER = ['proven', 'unconfirmed', 'hardening'];
export const TIER_LABEL = {
  proven: { text: 'Proven', tone: 'red', title: 'The scan showed the harm itself' },
  unconfirmed: { text: 'Check by hand', tone: 'orange', title: 'A real signal the scan could not prove' },
  hardening: { text: 'Hardening', tone: 'gray', title: 'A missing defence; nothing was shown to be exploitable' },
};

/** The tier of *finding*: the server's, or worked out the same way for one stored before tiers existed. */
export function findingTier(finding) {
  if (!finding) return 'hardening';
  if (TIER_ORDER.includes(finding.tier)) return finding.tier;
  if (finding.source === 'qa') return 'proven';
  if (finding.check_id === 'SEC-XSS-REFLECTED') return finding.confidence >= 1 ? 'proven' : 'unconfirmed';
  if (PROVEN_CHECKS.has(finding.check_id)) return 'proven';
  return finding.check_id === 'SEC-CSRF' ? 'unconfirmed' : 'hardening';
}

/** Findings with proven ones first, then by severity (the order a reader should act in). */
export function byTier(findings) {
  return [...(findings || [])].sort((a, b) => TIER_ORDER.indexOf(findingTier(a)) - TIER_ORDER.indexOf(findingTier(b))
    || SEVERITY_ORDER.indexOf(a.severity) - SEVERITY_ORDER.indexOf(b.severity));
}

/** How many findings of each tier: { proven, unconfirmed, hardening }. */
export function tierCounts(findings) {
  const counts = { proven: 0, unconfirmed: 0, hardening: 0 };
  for (const f of findings || []) counts[findingTier(f)] += 1;
  return counts;
}

/** How sure a finding is, as a reviewer reads it: proven in a real browser, or worth a manual look. */
export function confidenceLabel(finding) {
  if (!finding) return null;
  if (finding.confidence >= 1 && finding.check_id === 'SEC-XSS-REFLECTED') return { text: 'Confirmed in a real browser', tone: 'green' };
  if (finding.confidence <= 0.5) return { text: 'Not confirmed — check by hand', tone: 'orange' };
  return null;
}

export function retestStats(retests = {}) {
  const all = Object.values(retests);
  const pass = all.filter((r) => r.result === 'pass').length;
  return { total: all.length, pass, rate: all.length ? pass / all.length : null };
}

export function healthStats(samples = []) {
  const ok = samples.filter((s) => s.ok);
  const last = samples[samples.length - 1];
  return {
    online: Boolean(last?.ok),
    dbDown: Boolean(last?.ok && last.db === 'error'),
    dbError: last?.dbError || null,
    successRate: samples.length ? ok.length / samples.length : null,
    latency: last?.ok ? last.ms : null,
  };
}

/** "1 test", "3 tests" ("1 fix", "2 fixes" with *many*): a count with its noun in agreement. */
export const plural = (n, word, many) => `${n} ${n === 1 ? word : many || `${word}s`}`;

export const pct = (v, digits = 1) => (v == null ? '—' : `${(v * 100).toFixed(digits)}%`);

export const DEPLOY_ACTIVE = ['queued', 'deploying', 'verifying', 'rolling_back'];
export const DEPLOY_LABEL = {
  queued: 'Queued', deploying: 'Deploying', verifying: 'Verifying', rolling_back: 'Rolling back', verified: 'Verified',
  failed: 'Failed', rolled_back: 'Rolled back', rollback_failed: 'Rollback failed', error: 'Error',
};

/** Loop state of stage 6 from the newest deployment. */
export function deployState(deployments = [], projects = []) {
  const d = deployments[0];
  if (!d) {
    const configured = projects.some((p) => p.deploy_hook_url);
    return { state: 'idle', note: configured ? 'Ready to deploy' : 'Add a deploy hook' };
  }
  const short = d.commit ? ` · ${d.commit.slice(0, 7)}` : '';
  if (DEPLOY_ACTIVE.includes(d.status)) return { state: 'running', note: `${DEPLOY_LABEL[d.status]}${short}` };
  if (d.status === 'verified') return { state: 'done', note: `Verified${short}` };
  if (d.status === 'rolled_back') return { state: 'waiting', note: 'Rolled back' };
  return { state: 'failed', note: DEPLOY_LABEL[d.status] || d.status };
}

/**
 * Parse a backend timestamp.  SQLite-backed endpoints return naive ISO
 * strings that are actually UTC; without a zone, browsers would read them as
 * local time.
 */
export function toDate(iso) {
  if (!iso) return new Date(NaN);
  const hasZone = /([zZ]|[+-]\d\d:?\d\d)$/.test(iso);
  return new Date(hasZone ? iso : `${iso}Z`);
}

export function timeAgo(iso) {
  if (!iso) return '';
  const s = Math.max(0, Math.round((Date.now() - toDate(iso).getTime()) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

/** "in 5m" for a future time, "due now" once it has passed. */
export function timeUntil(iso) {
  if (!iso) return '';
  const s = Math.round((toDate(iso).getTime() - Date.now()) / 1000);
  if (s <= 0) return 'due now';
  if (s < 3600) return `in ${Math.max(1, Math.round(s / 60))}m`;
  if (s < 86400) return `in ${Math.round(s / 3600)}h`;
  return `in ${Math.round(s / 86400)}d`;
}

/** Returns an error message for anything but a single http(s) URL, else null. */
export function urlError(value) {
  const v = (value || '').trim();
  if (!v) return 'Enter a URL.';
  if ((v.match(/https?:\/\//gi) || []).length > 1) return 'That looks like two URLs joined together — paste just one.';
  try {
    const u = new URL(v);
    if (!['http:', 'https:'].includes(u.protocol)) return 'Use an http:// or https:// URL.';
  } catch {
    return 'Not a valid URL — include http:// or https://.';
  }
  return null;
}

// ── Test results in reports ────────────────────────────────

/** Test types in report order, with what a passing test of that type verified (for runs before checks were recorded). */
export const TEST_GROUPS = [
  { key: 'smoke', label: 'Smoke', about: 'Page loads; title and body render' },
  { key: 'functional', label: 'Goal scenario', about: 'The written goal: form filled and its outcome checked' },
  { key: 'explored', label: 'AI-explored goal', about: 'The goal as the AI explorer reached it, replayed' },
  { key: 'content', label: 'Content', about: 'The main heading is on the page' },
  { key: 'link', label: 'Linked pages', about: 'Linked page loads with its title and heading' },
  { key: 'route', label: 'Code routes', about: 'Route found in the code loads' },
  { key: 'ai', label: 'AI-written tests', about: 'Scenario written by the AI planner' },
  { key: 'saved', label: 'Saved tests', about: 'Saved test' },
];
const GROUP_KEYS = new Set(TEST_GROUPS.map((g) => g.key));

export const groupOf = (t) => (GROUP_KEYS.has(t.category) ? t.category : 'saved');

export function resultLabel(t) {
  return t.healed && t.status === 'PASSED' ? 'HEALED' : t.status;
}

export function formatDuration(ms) {
  if (ms == null) return null;
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} s`;
}

/** What a result says in its Details cell: the error when it failed, else what it checked. */
export function testDetail(t) {
  const time = formatDuration(t.duration_ms);
  if (t.status === 'FAILED' && t.error) {
    return { kind: 'error', text: t.error.split('\n')[0].replace(/\\n/g, ' '), time };
  }
  const checks = (t.checks || []).filter(Boolean);
  const about = TEST_GROUPS.find((g) => g.key === groupOf(t)).about;
  const parts = [checks.length ? checks.join(' · ') : about];
  if (t.healed) parts.push('a broken locator was healed');
  if (t.status === 'FAILED') parts.push('failed without an error message');
  return { kind: t.status === 'FAILED' ? 'error' : 'ok', text: parts.join(' — '), time };
}

/** How often a project runs again by itself: [minutes, label]. */
export const SCHEDULES = [
  [null, 'Off'], [15, 'Every 15 min'], [30, 'Every 30 min'], [60, 'Hourly'], [180, 'Every 3 hours'],
  [360, 'Every 6 hours'], [720, 'Every 12 hours'], [1440, 'Daily'], [10080, 'Weekly'],
];
