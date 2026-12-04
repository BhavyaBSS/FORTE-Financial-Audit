import { CheckCircle2, Link2, CircleHelp, Minus, TriangleAlert } from 'lucide-react';
import { STATUS } from '../lib/status';
import type { MovementStatus } from '../types/report';

function HalfTick({ size = 15 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <circle cx="12" cy="12" r="9.5" />
      <path d="M7.5 12.5l3 3" />
      <path d="M13.5 13.5l3-4" strokeDasharray="1 3.2" />
    </svg>
  );
}

function StatusIcon({ status, size = 15 }: { status: MovementStatus; size?: number }) {
  const p = { size, 'aria-hidden': true, strokeWidth: 2.2 } as const;
  switch (status) {
    case 'verified': return <CheckCircle2 {...p} />;
    case 'partial': return <HalfTick size={size} />;
    case 'indirect': return <Link2 {...p} />;
    case 'unverified': return <CircleHelp {...p} />;
    case 'insufficient_evidence': return <Minus {...p} />;
    case 'llm_error': return <TriangleAlert {...p} />;
  }
}

/** Colour + icon + word, always together. */
export function StatusChip({ status }: { status: MovementStatus }) {
  const m = STATUS[status];
  const c = `rgb(var(${m.tone}))`;
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[13px] font-semibold leading-none"
      style={{ color: c, border: `1px ${m.filled ? 'solid' : 'dashed'} rgb(var(${m.tone}) / 0.55)`, background: m.filled ? `rgb(var(${m.tone}) / 0.1)` : 'transparent' }}
    >
      <StatusIcon status={status} />
      {m.label}
    </span>
  );
}
