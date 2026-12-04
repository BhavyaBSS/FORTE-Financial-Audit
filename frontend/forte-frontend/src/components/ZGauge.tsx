import { motion } from 'framer-motion';
import { useWidth } from '../lib/hooks';
import { num } from '../lib/format';
import { Z_DISTRESS_BELOW, Z_SAFE_ABOVE } from '../lib/zone';

const MIN = -2;
const MAX = 8;
const H = 112;

interface Props {
  value: number | null;
  priorValue: number | null;
}

/**
 * Horizontal Z'' gauge, drawn in real pixels so labels stay 12px on a phone.
 * Thresholds 1.1 and 2.6 are marked; an off-scale score pins to the edge and says so.
 * Solid dot = this year, hollow dot = prior year (the legend sits in the hero next to the gauge).
 */
export function ZGauge({ value, priorValue }: Props) {
  const [ref, w] = useWidth<HTMLDivElement>(320);
  const pad = 16;
  const track = Math.max(220, w) - pad * 2;
  const x = (v: number) => pad + ((Math.min(MAX, Math.max(MIN, v)) - MIN) / (MAX - MIN)) * track;
  const barY = 44;
  const barH = 14;
  const off = value != null && (value > MAX || value < MIN);
  const label =
    value == null
      ? 'Z″ score not available.'
      : `Z″ score ${num(value)} on a scale from ${MIN} to ${MAX}. Distress below ${Z_DISTRESS_BELOW}, safe above ${Z_SAFE_ABOVE}.${priorValue != null ? ` Prior year ${num(priorValue)}.` : ''}`;
  const segs = [
    { from: MIN, to: Z_DISTRESS_BELOW, v: '--zone-distress', name: 'Distress' },
    { from: Z_DISTRESS_BELOW, to: Z_SAFE_ABOVE, v: '--zone-grey', name: 'Grey' },
    { from: Z_SAFE_ABOVE, to: MAX, v: '--zone-safe', name: 'Safe' },
  ];
  const px = value == null ? pad : x(value);
  const labelW = 52;
  const labelRel = Math.min(pad + track + pad - labelW, Math.max(0, px - labelW / 2)) - px; // keeps the value tag inside the svg

  return (
    <div ref={ref} className="w-full">
      <svg width={track + pad * 2} height={H} role="img" aria-label={label} className="block max-w-full">
        {segs.map((s, i) => {
          const x0 = x(s.from);
          const x1 = x(s.to);
          const gapL = i > 0 ? 1.5 : 0;
          const gapR = i < 2 ? 1.5 : 0;
          return (
            <g key={s.name}>
              <rect x={x0 + gapL} y={barY} width={Math.max(0, x1 - x0 - gapL - gapR)} height={barH} rx={i === 1 ? 2 : 7} fill={`rgb(var(${s.v}))`} opacity={value == null ? 0.2 : 0.75} />
              <text x={(x0 + x1) / 2} y={barY + barH + 36} textAnchor="middle" fontSize="12" fontWeight="600" fill={`rgb(var(${s.v}))`}>{s.name}</text>
            </g>
          );
        })}
        {[Z_DISTRESS_BELOW, Z_SAFE_ABOVE].map((t) => (
          <g key={t}>
            <line x1={x(t)} x2={x(t)} y1={barY - 3} y2={barY + barH + 5} stroke="rgb(var(--ink))" strokeWidth="1.5" />
            <text x={x(t)} y={barY + barH + 20} textAnchor="middle" fontSize="12" fill="rgb(var(--ink2))">{t}</text>
          </g>
        ))}

        {priorValue != null && value != null && (
          <circle cx={x(priorValue)} cy={barY + barH / 2} r="4.5" fill="rgb(var(--bg))" stroke="rgb(var(--ink))" strokeWidth="2" />
        )}

        {value != null && (
          // the pointer is drawn around x=0 and slid into place, so a resize glides instead of replaying the entrance
          <motion.g initial={{ x: x(MIN) }} animate={{ x: px }} transition={{ type: 'spring', stiffness: 70, damping: 16 }}>
            <rect x={labelRel} y={2} width={labelW} height="22" rx="6" fill="rgb(var(--ink))" />
            <text x={labelRel + labelW / 2} y={17.5} textAnchor="middle" fontSize="13" fontWeight="700" fill="rgb(var(--bg))">{num(value)}</text>
            <path d={`M0 ${barY - 4} l-6 -11 h12 z`} fill="rgb(var(--ink))" />
            <circle cx={0} cy={barY + barH / 2} r="6" fill="rgb(var(--ink))" stroke="rgb(var(--bg))" strokeWidth="2" />
          </motion.g>
        )}
        {off && (
          <text x={value! > MAX ? px : px} y={barY + barH + 54} textAnchor={value! > MAX ? 'end' : 'start'} fontSize="12" fill="rgb(var(--amber))">off scale ({num(value)})</text>
        )}
      </svg>
    </div>
  );
}
