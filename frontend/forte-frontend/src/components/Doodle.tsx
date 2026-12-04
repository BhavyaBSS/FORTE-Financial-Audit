import { motion } from 'framer-motion';

/**
 * A statement page with a magnifier sliding down it. Pure illustration: it carries no figures.
 * `progress` draws ticks beside rows as stages complete (used on the progress screen).
 */
export function ScanDoodle({ ticks = 0, still = false, className = '' }: { ticks?: number; still?: boolean; className?: string }) {
  const rows = Array.from({ length: 9 }, (_, i) => i);
  const lensPath = { x: [0, 26, 8, 30, 0], y: [0, 52, 104, 150, 0] };
  return (
    <svg viewBox="0 0 320 300" className={className} role="img" aria-label="A magnifying glass scanning down a financial statement" fill="none">
      <rect x="40" y="14" width="190" height="262" rx="12" fill="rgb(var(--surface2))" stroke="rgb(var(--line-strong))" strokeWidth="2" />
      <rect x="62" y="38" width="96" height="9" rx="4.5" fill="rgb(var(--ink2))" opacity="0.7" />
      <rect x="62" y="56" width="58" height="6" rx="3" fill="rgb(var(--ink3))" opacity="0.6" />
      {rows.map((i) => {
        const y = 86 + i * 20;
        const w = 46 + ((i * 37) % 52);
        return (
          <g key={i}>
            <rect x="62" y={y} width={w} height="6" rx="3" fill="rgb(var(--ink3))" opacity="0.55" />
            <rect x="170" y={y} width="42" height="6" rx="3" fill="rgb(var(--ink2))" opacity="0.5" />
            {i < ticks && <path d={`M${222} ${y + 3}l4 4 8-9`} stroke="rgb(var(--mint))" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />}
          </g>
        );
      })}
      <motion.g
        initial={false}
        animate={still ? { x: 0, y: 40 } : lensPath}
        transition={still ? { duration: 0 } : { duration: 7, repeat: Infinity, ease: 'easeInOut' }}
      >
        <circle cx="168" cy="110" r="42" fill="rgb(var(--accent) / 0.14)" stroke="rgb(var(--accent-ink))" strokeWidth="4" />
        <path d="M132 100a38 38 0 0 1 22-26" stroke="rgb(var(--ink))" strokeWidth="3" strokeLinecap="round" opacity="0.6" />
        <line x1="198" y1="141" x2="244" y2="190" stroke="rgb(var(--accent-ink))" strokeWidth="9" strokeLinecap="round" />
      </motion.g>
    </svg>
  );
}
