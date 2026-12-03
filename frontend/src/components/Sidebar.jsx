import React, { useEffect, useState } from 'react';
import {
  History, Layers, LayoutDashboard, ScrollText, Settings, ShieldCheck, ShieldHalf, Target, Wand2,
} from 'lucide-react';
import { getHeals } from '../services/api';

/** The main pages, in the order people use them: what happened, what to run, what needs a decision, then writing tests. */
export const NAV = [
  { id: 'home', label: 'Dashboard', icon: LayoutDashboard },
  { id: 'autopilot', label: 'Projects', icon: Layers },
  { id: 'runs', label: 'Runs', icon: History },
  { id: 'healing', label: 'Self-Healing', icon: Wand2 },
  { id: 'security', label: 'Security', icon: ShieldHalf },
  { id: 'studio', label: 'Test Studio', icon: Target },
];
/** In the account menu on a desktop, at the end of the drawer on a phone. */
export const NAV_SECONDARY = [
  { id: 'profile', label: 'Settings', icon: Settings },
  { id: 'audit', label: 'Audit log', icon: ScrollText },
  { id: 'privacy', label: 'Privacy', icon: ShieldCheck },
];

export function Logo({ size = 40 }) {
  // One ink hexagon with the test frame cut out of it: takes the text colour, so it follows the theme
  return (
    <svg width={size} height={size} viewBox="0 0 48 48" aria-hidden="true">
      <path fill="currentColor" fillRule="evenodd" d="M24 3 42 13.5v21L24 45 6 34.5v-21ZM24 13l-9 5.2v10.5l9 5.3 9-5.3V18.2Z" />
    </svg>
  );
}

function Link({ item, page, onNavigate, count }) {
  const active = page === item.id;
  return (
    <button type="button" className={`side-link ${active ? 'active' : ''}`} aria-current={active ? 'page' : undefined}
      onClick={() => onNavigate(item.id)}>
      {item.label}
      {count > 0 && <><span className="side-count" aria-hidden="true">{count}</span><span className="visually-hidden">, {count} to review</span></>}
    </button>
  );
}

/**
 * The main navigation.  On a desktop it is a row of text tabs in the top bar;
 * on a phone it is a drawer.  Settings, Audit log and Privacy are in the
 * account menu on a desktop, and at the end of the drawer on a phone.
 * Self-Healing carries how many heals wait for a decision.
 */
export default function Sidebar({ page, onNavigate, open, onClose }) {
  const [toReview, setToReview] = useState(0);

  // Recounted on each page change, so approving the last heal clears the count
  useEffect(() => {
    let alive = true;
    getHeals().then((d) => alive && setToReview(d?.pending || 0)).catch(() => {});
    return () => { alive = false; };
  }, [page]);

  // Escape closes the drawer
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  const go = (id) => { onNavigate(id); onClose(); };

  return (
    <>
      {open && <button type="button" className="side-scrim" aria-label="Close menu" onClick={onClose} />}
      <aside className={`sidebar ${open ? 'open' : ''}`} aria-label="Sidebar">
        <button type="button" className="side-brand" onClick={() => go('home')}>
          <Logo size={22} />
          <span className="side-brand-name">TestSphere</span>
        </button>

        <nav className="side-nav" aria-label="Main">
          {NAV.map((item) => (
            <Link key={item.id} item={item} page={page} onNavigate={go} count={item.id === 'healing' ? toReview : 0} />
          ))}
        </nav>

        <nav className="side-nav side-more" aria-label="More">
          {NAV_SECONDARY.map((item) => <Link key={item.id} item={item} page={page} onNavigate={go} />)}
        </nav>
      </aside>
    </>
  );
}
