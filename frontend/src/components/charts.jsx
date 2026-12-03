/**
 * Small SVG charts shared by the cards.  Colours come
 * from CSS classes (theme tokens), so they follow light and dark mode.
 */
import React from 'react';

/** Latency sparkline of the health probes; failed probes are red ticks. */
export function Sparkline({ samples, height = 40 }) {
  const W = 300;
  const ok = samples.filter((s) => s.ok);
  if (samples.length < 2) return null;
  const max = Math.max(50, ...ok.map((s) => s.ms));
  const x = (i) => (i / (samples.length - 1)) * W;
  const y = (ms) => height - 3 - (Math.min(ms, max) / max) * (height - 6);
  // One line segment per run of successful probes
  const segments = [[]];
  samples.forEach((s, i) => {
    if (s.ok) segments[segments.length - 1].push(`${x(i).toFixed(1)},${y(s.ms).toFixed(1)}`);
    else segments.push([]);
  });
  const line = segments.filter((seg) => seg.length).map((seg) => `M${seg.join(' L')}`).join(' ');
  return (
    <svg className="spark" viewBox={`0 0 ${W} ${height}`} preserveAspectRatio="none" role="img"
      aria-label={`API latency over the last ${samples.length} checks, up to ${Math.round(max)} ms`}>
      {line && <path className="spark-line" d={line} vectorEffect="non-scaling-stroke" />}
      {samples.map((s, i) => (s.ok ? null : <rect key={i} className="spark-fail" x={x(i) - 1.5} y={0} width={3} height={height} />))}
    </svg>
  );
}

/** Placeholder lines while data loads. */
export function Skeleton({ lines = 3, block = false }) {
  return (
    <div className="stack-sm" aria-hidden="true">
      {block && <span className="skeleton block" />}
      {Array.from({ length: lines }, (_, i) => <span key={i} className="skeleton line" />)}
    </div>
  );
}
