import React, { useEffect, useState } from 'react';
import { LogOut, Save, ShieldCheck, Trash2 } from 'lucide-react';
import { useAuth } from '../state/Auth';
import { useWorkspace } from '../state/Workspace';
import { deleteMe, getMe, updateMe } from '../services/api';
import { timeAgo, toDate } from '../lib/derive';
import Integrations from '../components/Integrations';
import CodebaseIngestion from '../components/CodebaseIngestion';
import ApiTokens from '../components/ApiTokens';

const PROVIDERS = {
  password: 'Email & password', 'google.com': 'Google', 'github.com': 'GitHub', phone: 'Phone (SMS code)',
  anonymous: 'Guest (no account)', local: 'Local (sign-in off)',
};

export function initialsOf(name) {
  return (name || '').split(/[\s._@-]+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join('') || '?';
}

const PROVIDER = { 'nvidia-gemma': 'NVIDIA Gemma', 'nvidia-nemotron': 'NVIDIA Nemotron', groq: 'Groq', gemini: 'Google Gemini' };

/** Which AI model plans, explores and heals: one provider, or a chain that falls through on limits. */
function ModelCard({ llm }) {
  if (!llm) return null;
  if (llm.provider === 'mock') {
    return <p className="hint m-0">No AI model is configured (offline, scripted planner). Set <span className="mono">LLM_PROVIDER</span> on the server to plan, explore and heal with a model.</p>;
  }
  if (llm.provider !== 'chain') {
    return <dl className="kv"><dt>Provider</dt><dd>{llm.provider}</dd><dt>Model</dt><dd className="mono">{llm.model}</dd></dl>;
  }
  return (
    <>
      <p className="hint m-0">Each request goes to the first provider that can answer; one that hits its limit is set aside until it resets.</p>
      <ol className="list">
        {(llm.chain || []).map((c) => (
          <li key={c.name}>
            <b>{PROVIDER[c.name] || c.name}</b> <span className="mono small muted">{c.model}</span>{' '}
            {c.benched_seconds > 0
              ? <span className="pill orange">Resting {Math.ceil(c.benched_seconds / 60)} min</span>
              : <span className="pill green">Ready</span>}
          </li>
        ))}
      </ol>
    </>
  );
}

const CONFIRM_PHRASE = 'DELETE MY ACCOUNT';

/** Right to erasure: removes every document the user owns and their sign-in account. */
export function DeleteAccount({ onDeleted }) {
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function onDelete(e) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await deleteMe(typed);
      onDeleted(result);
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  if (!open) {
    return (
      <button type="button" className="btn btn-danger" onClick={() => setOpen(true)}>
        <Trash2 size={16} /> Delete account…
      </button>
    );
  }
  return (
    <form className="form-stack" onSubmit={onDelete}>
      <p className="small m-0">
        This permanently erases your projects, test cases, results, pipeline runs, findings, blueprints, audit
        trail and profile, and deletes your sign-in account. It cannot be undone.
      </p>
      <label className="field">
        Type <span className="mono">{CONFIRM_PHRASE}</span> to confirm
        <input className="input" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} />
      </label>
      {error && <div className="error-text" role="alert">{error}</div>}
      <div className="row">
        <button type="submit" className="btn btn-danger" disabled={busy || typed !== CONFIRM_PHRASE}>
          <Trash2 size={16} /> {busy ? 'Deleting…' : 'Delete everything'}
        </button>
        <button type="button" className="link-btn" onClick={() => { setOpen(false); setTyped(''); setError(null); }} disabled={busy}>Cancel</button>
      </div>
    </form>
  );
}

export default function Profile({ onNavigate }) {
  const auth = useAuth();
  const ws = useWorkspace();
  const { refresh, setOperator } = ws;
  const [me, setMe] = useState(null);
  const [form, setForm] = useState({ display_name: '', organization: '', job_title: '' });
  const [error, setError] = useState(null);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    getMe().then((data) => {
      setMe(data);
      setForm({ display_name: data.display_name || '', organization: data.organization || '', job_title: data.job_title || '' });
    }).catch((err) => setError(err.message));
  }, []);

  async function onSave(e) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    setSaved(false);
    try {
      const data = await updateMe(form);
      setMe(data);
      if (data.local && data.display_name) setOperator(data.display_name);
      setSaved(true);
      refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setSaving(false);
    }
  }

  const name = me?.display_name || auth.user?.name || auth.user?.email || 'You';
  const stats = me?.stats;

  return (
    <div className="page page-form">
      <div className="page-title">
        <div>
          <h1>Settings</h1>
          <p>Your account, the services TestSphere connects to, and the AI model it uses.</p>
        </div>
        {auth.mode === 'firebase' && (
          <button type="button" className="btn" onClick={auth.signOut}><LogOut size={16} /> Sign out</button>
        )}
      </div>

      {error && <div className="alert-banner inline" role="alert">{error}</div>}

      <div className="grid-main-side">
        <section className="card">
          <div className="profile-head">
            {me?.photo_url
              ? <img className="avatar avatar-lg" src={me.photo_url} alt="" referrerPolicy="no-referrer" />
              : <span className="avatar avatar-lg">{initialsOf(name)}</span>}
            <div className="min-w-0">
              <div className="profile-name">{name}</div>
              <div className="muted cell-wrap">{me?.email || (me?.local ? 'Sign-in is off on this server — single local user' : '')}</div>
            </div>
          </div>
          <form className="form-stack" onSubmit={onSave}>
            <label className="field">
              Display name (shown on approvals, scans and pipeline runs)
              <input className="input" value={form.display_name} maxLength={80}
                onChange={(e) => setForm({ ...form, display_name: e.target.value })} />
            </label>
            <div className="form-row">
              <label className="field">
                Organization
                <input className="input" value={form.organization} maxLength={120}
                  onChange={(e) => setForm({ ...form, organization: e.target.value })} />
              </label>
              <label className="field">
                Job title
                <input className="input" value={form.job_title} maxLength={80}
                  onChange={(e) => setForm({ ...form, job_title: e.target.value })} />
              </label>
            </div>
            <div className="row">
              <button type="submit" className="btn btn-primary" disabled={saving || !me}><Save size={16} /> {saving ? 'Saving…' : 'Save profile'}</button>
              {saved && <span className="ok-text small">Saved.</span>}
            </div>
          </form>
        </section>

        <section className="card">
          <div className="card-head"><h3>Account</h3></div>
          <dl className="kv">
            <dt>Sign-in</dt><dd>{PROVIDERS[me?.provider] || me?.provider || '—'}</dd>
            <dt>User ID</dt><dd className="mono small">{me?.uid || '—'}</dd>
            <dt>Member since</dt><dd>{me?.member_since ? toDate(me.member_since).toLocaleDateString() : '—'}</dd>
            <dt>Last sign-in</dt><dd>{me?.last_login_at ? timeAgo(me.last_login_at) : '—'}</dd>
          </dl>
          <div className="stat-tiles">
            <div className="stat-tile"><div className="v">{stats?.projects ?? '—'}</div><div className="l">Projects</div></div>
            <div className="stat-tile"><div className="v">{stats?.pipeline_runs ?? '—'}</div><div className="l">Pipeline runs</div></div>
            <div className="stat-tile"><div className="v">{stats?.test_executions ?? '—'}</div><div className="l">Test executions</div></div>
            <div className="stat-tile"><div className="v">{stats?.open_findings ?? '—'}</div><div className="l">Open findings</div></div>
          </div>
          {stats?.last_run && (
            <div className="small">
              Last pipeline: <span className={`status run-${stats.last_run.status}`}>{stats.last_run.status}</span>{' '}
              #{stats.last_run.id} · {stats.last_run.project_name}
              {stats.last_run.finished_at ? ` · ${timeAgo(stats.last_run.finished_at)}` : ''}
            </div>
          )}
          <div className="popover-links">
            <button type="button" className="chip" onClick={() => onNavigate('autopilot')}>Projects</button>
            <button type="button" className="chip" onClick={() => onNavigate('audit', { query: name })}>My activity</button>
          </div>
        </section>
      </div>

      <Integrations />
      <CodebaseIngestion />
      {auth.mode === 'firebase' && <ApiTokens />}

      <section className="card">
        <div className="card-head"><h3>AI model</h3></div>
        {ws.system ? <ModelCard llm={ws.system.llm} /> : <p className="hint m-0">Loading…</p>}
      </section>

      <section className="card">
        <div className="card-head"><h3>Your data</h3></div>
        <p className="small m-0">
          Only you can see your projects and results. Read what is stored and where in the{' '}
          <button type="button" className="link-btn" onClick={() => onNavigate('privacy')}>
            <ShieldCheck size={14} /> privacy notice
          </button>.
        </p>
        {auth.mode === 'firebase'
          ? <DeleteAccount onDeleted={() => auth.signOut()} />
          : <p className="muted small m-0">Sign-in is off on this server, so there is no personal account to delete.</p>}
      </section>
    </div>
  );
}
