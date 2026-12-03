import React from 'react';
import AttackerAgent from './AttackerAgent';
import RemediationBridge from './RemediationBridge';
import ValidationEngine from './ValidationEngine';

/** Find → fix → verify, in the order a reader works through them. */
export const SECURITY_TABS = [
  { id: 'attacker', label: 'Findings', view: AttackerAgent },
  { id: 'remediation', label: 'Fixes', view: RemediationBridge },
  { id: 'validation', label: 'Retests and deploys', view: ValidationEngine },
];

export default function Security({ onNavigate, params }) {
  const tab = SECURITY_TABS.find((t) => t.id === params?.tab) || SECURITY_TABS[0];
  const View = tab.view;
  return (
    <div className="page">
      <div className="page-title">
        <div>
          <h1>Security</h1>
          <p>What a scan found on your site, the fixes for it, and the retests that prove a fix worked.</p>
        </div>
      </div>
      <div className="tabs" role="tablist" aria-label="Security">
        {SECURITY_TABS.map((t) => (
          <button key={t.id} type="button" role="tab" aria-selected={t.id === tab.id}
            className={`tab ${t.id === tab.id ? 'active' : ''}`} onClick={() => onNavigate('security', { tab: t.id })}>
            {t.label}
          </button>
        ))}
      </div>
      <View onNavigate={onNavigate} params={params} />
    </div>
  );
}
