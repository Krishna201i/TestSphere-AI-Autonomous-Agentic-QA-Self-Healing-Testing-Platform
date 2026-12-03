import React, { useEffect, useMemo, useState } from 'react';
import {
  CheckCircle2, Circle, Copy, GitBranch, Loader2, MinusCircle, Play, RefreshCw, Rocket, Unplug, X, XCircle,
} from 'lucide-react';
import { useWorkspace } from '../state/Workspace';
import {
  cancelPipelineRun,
  deployProject,
  getDomainVerification,
  getProjectDatabase,
  linkProjectDatabase,
  quickPipeline,
  rotateWebhookSecret,
  runProjectPipeline,
  unlinkProjectDatabase,
  updateProject,
  verifyDomain,
  webhookUrl,
} from '../services/api';
import RunTrace from '../components/RunTrace';
import { RunHeadline } from '../components/Verdict';
import { STEPS } from './Home';
import { SCHEDULES, plural, timeAgo, timeUntil, urlError } from '../lib/derive';
import { usePaged } from '../lib/usePaged';
import Pager from '../components/Pager';

export { SCHEDULES } from '../lib/derive';
export const TRIGGER_LABEL = { manual: 'By hand', schedule: 'On its schedule', webhook: 'GitHub push' };
const ACTIVE = ['queued', 'running'];

export function StageIcon({ status }) {
  if (status === 'done') return <CheckCircle2 size={18} className="ok-text" />;
  if (status === 'failed') return <XCircle size={18} className="bad-text" />;
  if (status === 'running') return <Loader2 size={18} className="spin" />;
  if (status === 'skipped') return <MinusCircle size={18} className="muted" />;
  return <Circle size={18} className="muted" />;
}

export function RunStatus({ status }) {
  return <span className={`status run-${status}`}>{status}</span>;
}

function QuickRun({ onStarted }) {
  const { system } = useWorkspace();
  const [form, setForm] = useState({ url: '', prompt: '', repo_url: '' });
  // Settings for the project this run creates, so the first run already uses them
  const [profile, setProfile] = useState(DEFAULT_PROFILE);
  const [options, setOptions] = useState({ sign_in_first: false, active_scan: false });
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(e) {
    e.preventDefault();
    setError(null);
    const bad = urlError(form.url);
    if (bad) {
      setError(bad);
      return;
    }
    setBusy(true);
    try {
      const run = await quickPipeline({
        url: form.url.trim(), prompt: form.prompt.trim() || null, repo_url: form.repo_url.trim() || null,
        generation_profile: cleanProfile(profile), sign_in_first: options.sign_in_first, active_scan: options.active_scan,
      });
      onStarted(run);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <div className="card-head"><h3>Add a project</h3></div>
      <p className="card-sub">
        Give TestSphere your app&apos;s address. It reads the page, plans tests, runs each in a real browser, heals broken
        steps and scans security headers. The app becomes a project you can run again, on a schedule or on every push.
      </p>
      <form className="form-row" onSubmit={onSubmit}>
        <label className="field wide">
          Target URL
          <input className="input" value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} placeholder="https://your-app.example/" required />
        </label>
        <label className="field wide">
          What to test (optional)
          <input className="input" value={form.prompt} onChange={(e) => setForm({ ...form, prompt: e.target.value })} placeholder="e.g. log in and reach the dashboard" />
        </label>
        <label className="field">
          Git repository (optional)
          <input className="input" value={form.repo_url} onChange={(e) => setForm({ ...form, repo_url: e.target.value })} placeholder="https://github.com/you/app" />
        </label>
        <button className="btn btn-primary" type="submit" disabled={busy || profile.test_types.length === 0}>
          <Play size={16} /> {busy ? 'Starting…' : 'Run now'}
        </button>
      </form>
      <details className="run-settings">
        <summary>Settings for this run <span className="muted small">(kinds of tests, test data, sign-in, active scan; saved on the project)</span></summary>
        <div className="grid-2 mt-2">
          <div className="form-stack">
            <ProfileFields profile={profile} onChange={setProfile} />
          </div>
          <div className="form-stack">
            <label className="check">
              <input type="checkbox" checked={options.sign_in_first} onChange={(e) => setOptions({ ...options, sign_in_first: e.target.checked })} />
              Sign in first: run the goal&apos;s login test, then test linked pages signed in (for example &quot;log in with demo / secret&quot;)
            </label>
            {system?.active_scan && (
              <label className="check">
                <input type="checkbox" checked={options.active_scan} onChange={(e) => setOptions({ ...options, active_scan: e.target.checked })} />
                Active security scan: also send test attacks, only to a site you verified under Security → Sites for active testing
              </label>
            )}
            <p className="small muted m-0">
              These become the project&apos;s settings. Change them later under the project&apos;s Settings below.
            </p>
          </div>
        </div>
      </details>
      {error && <div className="error-text">{error}</div>}
    </section>
  );
}

/** A run in progress, as one line: what it is doing now, with a way to open or stop it. */
function ActiveRun({ run, onOpen, onCancelled }) {
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState(null);
  const stages = run.stages || [];
  const at = stages.findIndex((st) => st.status === 'running');

  async function cancel() {
    if (!window.confirm(`Cancel run #${run.id}? Tests not run yet are skipped, and the run cannot be resumed.`)) return;
    setError(null);
    setCancelling(true);
    try {
      await cancelPipelineRun(run.id);
      onCancelled();
    } catch (err) {
      setError(err.message);
    } finally {
      setCancelling(false);
    }
  }

  return (
    <section className="run-sheet" aria-live="polite">
      <p className="run-meta">
        <Loader2 size={14} className="spin icon-inline" aria-hidden="true" />{' '}
        Testing <b>{run.project_name}</b>
        {at >= 0 ? `: step ${at + 1} of ${stages.length}, ${stages[at].label}` : ': waiting to start'}
      </p>
      <RunTrace steps={STEPS} run={run} />
      <div className="row">
        <button type="button" className="btn btn-sm" onClick={() => onOpen(run.id)}>Open run #{run.id}</button>
        <button type="button" className="btn btn-sm btn-danger" onClick={cancel} disabled={cancelling}>
          <X size={13} /> {cancelling ? 'Cancelling…' : 'Cancel run'}
        </button>
      </div>
      {error && <div className="error-text" role="alert">{error}</div>}
    </section>
  );
}

function CopyField({ label, value }) {
  const [copied, setCopied] = useState(false);
  return (
    <label className="field">
      {label}
      <span className="copy-field">
        <input className="input mono small" readOnly value={value} onFocus={(e) => e.target.select()} />
        <button type="button" className="btn btn-sm" onClick={() => {
          navigator.clipboard?.writeText(value).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }).catch(() => {});
        }}><Copy size={13} /> {copied ? 'Copied' : 'Copy'}</button>
      </span>
    </label>
  );
}

const TEST_TYPES = [
  ['smoke', 'Smoke', 'the page loads'],
  ['functional', 'Functional', "your goal and the page's form"],
  ['negative', 'Negative', 'what must be refused: wrong password, empty or invalid input'],
  ['content', 'Content', 'the main heading is shown'],
  ['pages', 'Linked pages', 'linked pages and code routes render'],
  ['elements', 'Page elements', 'every field takes input, every button shows its label, every choice can be made'],
  ['validation', 'Field validation', 'fields stay required, keep their type and their length limit'],
  ['navigation', 'Navigation', 'every link is shown and leads where it says; reload and Back work'],
  ['accessibility', 'Accessibility', 'page language, image alt text, field names for screen readers'],
  ['responsive', 'Responsive layout', 'each page still shows its content at phone and tablet width'],
];
const DATA_KEYS = [['text', 'Text to type (search term, item)'], ['email', 'Email'], ['name', 'Name'],
  ['username', 'User name'], ['password', 'Password (never sent to the AI)']];
const COVERAGE_TYPES = ['elements', 'validation', 'navigation', 'accessibility', 'responsive'];
const DEFAULT_PROFILE = { test_types: TEST_TYPES.map((t) => t[0]), test_data: {}, max_ai_tests: 5, strict: false, acceptance: true, version: 2 };

/** A saved profile as the form shows it: one saved before the coverage kinds existed gets them (it never declined them). */
function storedProfile(saved) {
  if (!saved) return DEFAULT_PROFILE;
  const types = saved.test_types || DEFAULT_PROFILE.test_types;
  const upgraded = saved.version ? types : [...types, ...COVERAGE_TYPES.filter((t) => !types.includes(t))];
  return { ...DEFAULT_PROFILE, ...saved, test_types: upgraded, version: 2 };
}

/** The generation settings as form fields (controlled): kinds of tests, test data, AI tests, strict, broken-page check. */
function ProfileFields({ profile, onChange }) {
  const toggle = (type) => onChange({
    ...profile,
    test_types: profile.test_types.includes(type) ? profile.test_types.filter((t) => t !== type) : [...profile.test_types, type],
  });
  const setData = (key, value) => onChange({ ...profile, test_data: { ...profile.test_data, [key]: value } });
  return (
    <>
      <fieldset className="form-stack m-0">
        <legend className="small"><b>Kinds of tests</b></legend>
        {TEST_TYPES.map(([id, label, hint]) => (
          <label key={id} className="check">
            <input type="checkbox" checked={profile.test_types.includes(id)} onChange={() => toggle(id)} />
            {label} <span className="muted">— {hint}</span>
          </label>
        ))}
      </fieldset>
      <fieldset className="form-stack m-0">
        <legend className="small"><b>Test data</b> <span className="muted">(values typed into matching fields; your goal&apos;s values win)</span></legend>
        {DATA_KEYS.map(([key, label]) => (
          <label key={key} className="field">
            {label}
            <input className="input" type={key === 'password' ? 'password' : 'text'} autoComplete="off" value={profile.test_data[key] || ''}
              onChange={(e) => setData(key, e.target.value)} maxLength={200} />
          </label>
        ))}
      </fieldset>
      <label className="field">
        AI-written tests per run (0 = none; used when an AI model is configured)
        <input className="input" type="number" min={0} max={20} value={profile.max_ai_tests}
          onChange={(e) => onChange({ ...profile, max_ai_tests: Math.max(0, Math.min(20, Number(e.target.value) || 0)) })} />
      </label>
      <label className="check">
        <input type="checkbox" checked={profile.strict} onChange={(e) => onChange({ ...profile, strict: e.target.checked })} />
        Strict: leave out tests that only check a page renders
      </label>
      <label className="check">
        <input type="checkbox" checked={profile.acceptance} onChange={(e) => onChange({ ...profile, acceptance: e.target.checked })} />
        Broken-page check: run each new test once on a copy of the page with what it checks removed, to prove it can fail
      </label>
    </>
  );
}

/** The profile as the API takes it: empty test-data values left out. */
function cleanProfile(profile) {
  return { ...profile, test_data: Object.fromEntries(Object.entries(profile.test_data).filter(([, v]) => String(v).trim())) };
}

/** What the pipeline generates for this project: test types, test data, AI tests, strictness, broken-page check. */
function GenerationProfile({ project, onChanged }) {
  const [profile, setProfile] = useState(storedProfile(project.generation_profile));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => { setProfile(storedProfile(project.generation_profile)); }, [project.id, project.generation_profile]);


  async function save(e) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      await updateProject(project.id, { generation_profile: cleanProfile(profile) });
      setSaved(true);
      onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="form-stack" onSubmit={save}>
      <h4 className="section-title">Test generation</h4>
      <ProfileFields profile={profile} onChange={setProfile} />
      <div><button type="submit" className="btn btn-sm" disabled={busy || profile.test_types.length === 0}>{busy ? 'Saving…' : 'Save'}</button></div>
      {saved && <div className="small" role="status">Saved. The next run generates tests this way.</div>}
      {error && <div className="error-text" role="alert">{error}</div>}
    </form>
  );
}

/** Proof the project owns its site: active scans (real attack payloads) need it on a hosted server. */
function DomainVerification({ project }) {
  const [info, setInfo] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [message, setMessage] = useState(null);

  useEffect(() => {
    if (!project.app_url) return;
    getDomainVerification(project.id).then(setInfo).catch((err) => setError(err.message));
  }, [project.id, project.app_url]);

  async function verify() {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const result = await verifyDomain(project.id);
      setInfo(result);
      setMessage(result.message);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  if (!project.app_url) return null;
  const verified = info?.verified_at && info.verified_host === info.host;
  return (
    <div className="form-stack">
      <h4 className="section-title">Domain verification</h4>
      {verified ? (
        <div className="small">
          <span className="pill green">Verified</span>{' '}
          <b>{info.host}</b> <span className="muted">· {timeAgo(info.verified_at)}, valid {info.valid_days} days</span>
        </div>
      ) : (
        <p className="hint m-0">
          Active scans send real attack payloads, so they only run against a site you prove is yours: publish this token
          as a file at the address below, then verify.
        </p>
      )}
      {info && (
        <>
          <CopyField label="Token (the file's content)" value={info.token} />
          <CopyField label="Publish it at" value={info.file_url || ''} />
        </>
      )}
      <div>
        <button type="button" className="btn btn-sm" disabled={busy || !info} onClick={verify}>
          {busy ? 'Checking…' : verified ? 'Verify again' : 'Verify'}
        </button>
      </div>
      {message && <div className="small" role="status">{message}</div>}
      {error && <div className="error-text" role="alert">{error}</div>}
    </div>
  );
}

/** The app's database as a read-only input: runs report what the tests changed in it. */
function ProjectDatabase({ project, onChanged }) {
  const [info, setInfo] = useState(null);
  const [url, setUrl] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!project.database) {
      setInfo({ connected: false, tables: [] });
      return;
    }
    getProjectDatabase(project.id).then(setInfo).catch((err) => setError(err.message));
  }, [project.id, project.database]);

  async function act(fn) {
    setBusy(true);
    setError(null);
    try {
      setInfo(await fn());
      setUrl('');
      onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="form-stack">
      <h4 className="section-title">App database (read-only)</h4>
      {info?.connected ? (
        <>
          <div className="small">
            <b>{info.database}</b>
            {info.checked_at && <span className="muted"> · schema read {timeAgo(info.checked_at)}</span>}
          </div>
          {info.tables?.length > 0 && (
            <ul className="plain-list small">
              {info.tables.slice(0, 12).map((t) => (
                <li key={t.name}><span className="mono">{t.name}</span> <span className="muted">· {plural(t.rows, 'row')} · {plural(t.columns.length, 'column')}</span></li>
              ))}
              {info.tables.length > 12 && <li className="muted">and {info.tables.length - 12} more</li>}
            </ul>
          )}
          <p className="hint m-0">Each run reports which rows its tests added or changed, and whether your goal's values were stored.</p>
          <div>
            <button type="button" className="btn btn-sm btn-ghost" disabled={busy}
              onClick={() => act(async () => { await unlinkProjectDatabase(project.id); return { connected: false, tables: [] }; })}>
              <Unplug size={13} /> Unlink
            </button>
          </div>
        </>
      ) : (
        <form className="form-stack" onSubmit={(e) => { e.preventDefault(); act(() => linkProjectDatabase(project.id, url.trim())); }}>
          <p className="hint m-0">
            Link the database your app writes to and each run reports what its tests changed there. Use a read-only user;
            the URL is stored encrypted and never shown again.
          </p>
          <label className="field">
            Connection URL
            <input className="input mono" type="password" value={url} onChange={(e) => setUrl(e.target.value)} autoComplete="off"
              spellCheck={false} placeholder="postgresql://reader:password@host:5432/app" minLength={10} required />
          </label>
          <div><button type="submit" className="btn btn-sm" disabled={busy || url.trim().length < 10}>{busy ? 'Connecting…' : 'Link database'}</button></div>
        </form>
      )}
      {error && <div className="error-text" role="alert">{error}</div>}
    </div>
  );
}

function ProjectRow({ project, latest, onRun, onChanged, onDeployed }) {
  const [open, setOpen] = useState(false);
  const fromProject = (p) => ({
    app_url: p.app_url || '', repo_url: p.repo_url || '', prompt: p.prompt || '',
    slack_webhook_url: p.slack_webhook_url || '', notify_on: p.notify_on || 'failures',
    deploy_hook_url: p.deploy_hook_url || '', rollback_hook_url: p.rollback_hook_url || '',
    health_url: p.health_url || '', deploy_on_pass: Boolean(p.deploy_on_pass),
    sign_in_first: Boolean(p.sign_in_first), active_scan: Boolean(p.active_scan), auto_pr: Boolean(p.auto_pr),
  });
  const [form, setForm] = useState(() => fromProject(project));
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setForm(fromProject(project));
  }, [project.app_url, project.repo_url, project.prompt, project.slack_webhook_url, project.notify_on,
    project.deploy_hook_url, project.rollback_hook_url, project.health_url, project.deploy_on_pass,
    project.sign_in_first, project.active_scan, project.auto_pr]); // eslint-disable-line react-hooks/exhaustive-deps

  async function act(fn) {
    setError(null);
    setBusy(true);
    try {
      await fn();
      onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  const active = latest && ACTIVE.includes(latest.status);
  return (
    <>
      <tr>
        <td className="cell-wrap"><b>{project.name}</b><div className="small muted mono">{project.app_url || 'no app URL'}</div></td>
        <td className="cell-wrap">
          {latest ? (
            <>
              <div className="strong">{active ? 'Testing…' : <RunHeadline run={latest} />}</div>
              <div className="small muted"><a href={`#/runs/${latest.id}`}>Run #{latest.id}</a>, {timeAgo(latest.finished_at || latest.started_at || latest.created_at)}</div>
            </>
          ) : project.last_run_status ? <RunStatus status={project.last_run_status} /> : <span className="muted small">Never run</span>}
        </td>
        <td>
          <select className="input select-sm" aria-label={`Schedule for ${project.name}`} value={project.schedule_minutes || ''} disabled={busy || !project.app_url}
            onChange={(e) => act(() => updateProject(project.id, { schedule_minutes: e.target.value ? Number(e.target.value) : null }))}>
            {SCHEDULES.map(([v, l]) => <option key={l} value={v || ''}>{l}</option>)}
          </select>
          {project.next_run_at && <div className="small muted">next run {timeUntil(project.next_run_at)}</div>}
        </td>
        <td className="text-right nowrap">
          <button type="button" className="btn btn-sm" onClick={() => setOpen(!open)} aria-expanded={open}>Settings</button>{' '}
          {project.deploy_hook_url && (
            <>
              <button type="button" className="btn btn-sm" disabled={busy} title="Deploy, check health and smoke tests, roll back on failure"
                onClick={() => act(async () => { await deployProject(project.id); onDeployed(); })}>
                <Rocket size={13} /> Deploy
              </button>{' '}
            </>
          )}
          <button type="button" className="btn btn-sm btn-primary" disabled={busy || active || !project.app_url}
            onClick={() => act(async () => onRun(await runProjectPipeline(project.id)))}>
            <Play size={13} /> {active ? 'Running' : 'Run now'}
          </button>
        </td>
      </tr>
      {(open || error) && (
        <tr className="row-detail">
          <td colSpan={4}>
            {open && (
              <div className="settings-grid">
                <form className="form-stack" onSubmit={(e) => { e.preventDefault(); act(() => updateProject(project.id, form)); }}>
                  <label className="field">App URL<input className="input" value={form.app_url} onChange={(e) => setForm({ ...form, app_url: e.target.value })} placeholder="https://app.example/" /></label>
                  <label className="field">Git repository<input className="input" value={form.repo_url} onChange={(e) => setForm({ ...form, repo_url: e.target.value })} placeholder="https://github.com/you/app" /></label>
                  <label className="field">What to test<input className="input" value={form.prompt} onChange={(e) => setForm({ ...form, prompt: e.target.value })} placeholder="optional" /></label>
                  <label className="check">
                    <input type="checkbox" checked={form.sign_in_first}
                      onChange={(e) => setForm({ ...form, sign_in_first: e.target.checked })} />
                    Sign in first: run the goal&apos;s login test, then test linked pages signed in (for example “log in with demo / secret”)
                  </label>
                  <label className="check">
                    <input type="checkbox" checked={form.auto_pr} disabled={!form.repo_url}
                      onChange={(e) => setForm({ ...form, auto_pr: e.target.checked })} />
                    Open pull requests automatically: each run commits its trusted tests to the repository as Playwright
                    files (one pull request, updated by later runs) and proposes its security fixes. Needs GitHub connected
                    or a Git credential with write access.
                  </label>
                  <label className="check">
                    <input type="checkbox" checked={form.active_scan}
                      onChange={(e) => setForm({ ...form, active_scan: e.target.checked })} />
                    Active security scan (sends test attacks — reflected XSS, SQL injection, open redirect; only for apps you own,
                    only where the server enables it, and once the domain is verified below)
                  </label>
                  <label className="field">
                    Chat alerts (Slack, Discord, Google Chat or Teams webhook URL)
                    <input className="input" value={form.slack_webhook_url} onChange={(e) => setForm({ ...form, slack_webhook_url: e.target.value })}
                      placeholder="https://hooks.slack.com/services/… or https://discord.com/api/webhooks/…" />
                  </label>
                  <label className="field">
                    Send an alert
                    <select className="input" value={form.notify_on} onChange={(e) => setForm({ ...form, notify_on: e.target.value })} disabled={!form.slack_webhook_url}>
                      <option value="failures">When a run fails or regresses</option>
                      <option value="always">After every run</option>
                    </select>
                  </label>
                  <h4 className="section-title mt-3">Verified deploy</h4>
                  <label className="field">
                    Deploy hook (Render, Vercel, Netlify, or a GitHub workflow's dispatch URL)
                    <input className="input" value={form.deploy_hook_url} onChange={(e) => setForm({ ...form, deploy_hook_url: e.target.value })}
                      placeholder="https://api.render.com/deploy/srv-…?key=…" />
                  </label>
                  <label className="field">
                    Rollback hook (optional; on Render or a GitHub workflow the last verified commit is redeployed)
                    <input className="input" value={form.rollback_hook_url} onChange={(e) => setForm({ ...form, rollback_hook_url: e.target.value })}
                      placeholder="A deploy hook for your stable version" />
                  </label>
                  <label className="field">
                    Health URL (default: the app URL)
                    <input className="input" value={form.health_url} onChange={(e) => setForm({ ...form, health_url: e.target.value })}
                      placeholder="https://app.example/health" />
                  </label>
                  <label className="check">
                    <input type="checkbox" checked={form.deploy_on_pass} disabled={!form.deploy_hook_url}
                      onChange={(e) => setForm({ ...form, deploy_on_pass: e.target.checked })} />
                    Deploy and verify automatically after a run passes with no regressions
                  </label>
                  <div><button type="submit" className="btn btn-sm" disabled={busy}>Save</button></div>
                </form>
                <div className="form-stack">
                  <div className="small"><GitBranch size={14} className="icon-inline" /> <b>Run on every push</b> — in GitHub: Settings → Webhooks → Add webhook, content type <span className="mono">application/json</span>, “Just the push event”.</div>
                  <CopyField label="Payload URL" value={webhookUrl(project.id)} />
                  <CopyField label="Secret" value={project.webhook_secret || ''} />
                  <div className="small">On GitLab: Settings → Webhooks, this URL, the same secret as the <i>Secret token</i>, trigger “Push events”.</div>
                  <CopyField label="GitLab URL" value={webhookUrl(project.id, 'gitlab')} />
                  <div><button type="button" className="btn btn-sm" disabled={busy} onClick={() => act(() => rotateWebhookSecret(project.id))}><RefreshCw size={13} /> New secret</button></div>
                  <ProjectDatabase project={project} onChanged={onChanged} />
                  <DomainVerification project={project} />
                  <GenerationProfile project={project} onChanged={onChanged} />
                </div>
              </div>
            )}
            {error && <div className="error-text">{error}</div>}
          </td>
        </tr>
      )}
    </>
  );
}

export default function Autopilot({ onNavigate }) {
  const { projects, refresh, system, pipelineRuns, refreshRuns, refreshDeployments } = useWorkspace();
  const runs = pipelineRuns || [];
  const projectPage = usePaged(projects, 8);
  const running = runs.filter((r) => ACTIVE.includes(r.status));

  const latestByProject = useMemo(() => {
    const map = {};
    for (const r of runs) if (!map[r.project_id]) map[r.project_id] = r;
    return map;
  }, [runs]);

  function started() {
    refreshRuns();
    refresh();
  }
  const openRun = (id) => onNavigate('runs', { tab: String(id) });
  const add = <QuickRun onStarted={started} />;

  return (
    <div className="page">
      <div className="page-title">
        <div>
          <h1>Projects</h1>
          <p>Each project is one app TestSphere tests. Run it now, on a schedule, or on every push to its repository.</p>
        </div>
        {runs.length > 0 && <button type="button" className="link-btn" onClick={() => onNavigate('runs')}>All runs →</button>}
      </div>

      {running.map((r) => <ActiveRun key={r.id} run={r} onOpen={openRun} onCancelled={started} />)}

      {projects.length === 0 && add}

      <section className="card">
        <div className="card-head"><h3>Your projects</h3><span className="muted small">{projects.length}</span></div>
        {system?.scheduler && !system.scheduler.enabled && (
          <div className="hint">The scheduler is turned off on this server (SCHEDULER_ENABLED=false); schedules are saved but will not fire.</div>
        )}
        {projects.length === 0 ? <div className="empty">No projects yet. Add one above with your app&apos;s address.</div> : (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Project</th><th>Last run</th><th>Schedule</th><th /></tr></thead>
              <tbody>
                {projectPage.items.map((p) => (
                  <ProjectRow key={p.id} project={p} latest={latestByProject[p.id]} onRun={started} onChanged={refresh}
                    onDeployed={() => { refreshDeployments(); onNavigate('validation'); }} />
                ))}
              </tbody>
            </table>
          </div>
        )}
        <Pager paged={projectPage} label="projects" />
      </section>

      {projects.length > 0 && add}
    </div>
  );
}
