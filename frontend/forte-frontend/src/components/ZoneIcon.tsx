import { CheckCircle2, CircleDashed, CircleHelp, TriangleAlert } from 'lucide-react';
import { ZONES, type IconName } from '../lib/zone';
import type { ZoneKey } from '../types/report';

const ICONS = { tick: CheckCircle2, caution: CircleHelp, warning: TriangleAlert, dashed: CircleDashed } as const;

export function ZoneIcon({ icon, size = 20 }: { icon: IconName; size?: number }) {
  const I = ICONS[icon];
  return <I size={size} aria-hidden strokeWidth={2.2} />;
}

/** Colour is never alone: the zone word and an icon always come with it. */
export function ZoneChip({ zone, className = '' }: { zone: ZoneKey; className?: string }) {
  const m = ZONES[zone];
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border border-zone/60 bg-zone/10 px-2.5 py-1 text-[13px] font-semibold leading-none text-zone ${className}`} data-zone={zone}>
      <ZoneIcon icon={m.icon} size={15} />
      {m.label}
    </span>
  );
}
