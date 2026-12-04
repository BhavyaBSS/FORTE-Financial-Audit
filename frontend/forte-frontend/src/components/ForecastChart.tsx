import { useWidth } from '../lib/hooks';
import { exact, fy, money } from '../lib/format';
import type { ForecastRow } from '../types/report';

/**
 * One item over time: solid line for reported years, dashed segment to the forecast, and an 80% range drawn
 * ONLY around the forecast point (never as a band along the history). Negative values run below a zero line.
 */
export function ForecastChart({ row, forYear, currency }: { row: ForecastRow; forYear: number; currency: string }) {
  const [ref, w] = useWidth<HTMLDivElement>(320);
  const H = 190;
  const padL = 56;
  const padR = 14;
  const padT = 16;
  const padB = 28;
  const pts = [...row.history].sort((a, b) => a.year - b.year);
  const years = [...pts.map((p) => p.year), forYear];
  const vals = [...pts.map((p) => p.value), row.forecast, ...(row.low != null ? [row.low] : []), ...(row.high != null ? [row.high] : [])];
  let lo = Math.min(...vals);
  let hi = Math.max(...vals);
  if (lo > 0 && hi / lo > 3) lo = 0;
  const span = hi - lo || Math.abs(hi) || 1;
  lo -= span * 0.06;
  hi += span * 0.06;
  const iw = Math.max(200, w) - padL - padR;
  const ih = H - padT - padB;
  const x = (yr: number) => padL + (years.length === 1 ? iw / 2 : ((yr - years[0]) / (forYear - years[0] || 1)) * iw);
  const y = (v: number) => padT + (1 - (v - lo) / (hi - lo)) * ih;
  const ticks = [lo + (hi - lo) * 0.06, (lo + hi) / 2, hi - (hi - lo) * 0.06];
  const path = pts.map((p, i) => `${i ? 'L' : 'M'}${x(p.year)} ${y(p.value)}`).join(' ');
  const last = pts[pts.length - 1];
  const fx = x(forYear);
  const aria = `${row.label}: ${pts.map((p) => `${fy(p.year)} ${money(p.value, currency)}`).join(', ')}. Forecast for ${fy(forYear)}: ${money(row.forecast, currency)}${row.low != null && row.high != null ? `, 80% range ${money(row.low, currency)} to ${money(row.high, currency)}` : ''}.`;

  return (
    <div ref={ref} className="w-full min-w-0 overflow-hidden">
      <svg width={Math.max(200, w)} height={H} role="img" aria-label={aria} className="block max-w-full">
        {ticks.map((t, i) => (
          <g key={i}>
            <line x1={padL} x2={padL + iw} y1={y(t)} y2={y(t)} stroke="rgb(var(--line))" strokeWidth="1" />
            <text x={padL - 8} y={y(t) + 4} textAnchor="end" fontSize="11" fill="rgb(var(--ink3))">{money(t, currency)}</text>
          </g>
        ))}
        {lo < 0 && hi > 0 && <line x1={padL} x2={padL + iw} y1={y(0)} y2={y(0)} stroke="rgb(var(--line-strong))" strokeWidth="1.2" />}

        {row.low != null && row.high != null && (
          <g>
            <rect x={fx - 9} y={y(row.high)} width="18" height={Math.max(2, y(row.low) - y(row.high))} rx="4" fill="rgb(var(--accent) / 0.28)" stroke="rgb(var(--accent-ink))" strokeWidth="1" />
          </g>
        )}
        {last && <line x1={x(last.year)} y1={y(last.value)} x2={fx} y2={y(row.forecast)} stroke="rgb(var(--ink))" strokeWidth="2" strokeDasharray="5 5" />}
        <path d={path} fill="none" stroke="rgb(var(--ink))" strokeWidth="2.2" strokeLinejoin="round" strokeLinecap="round" />
        {pts.map((p) => <circle key={p.year} cx={x(p.year)} cy={y(p.value)} r="4" fill="rgb(var(--ink))" stroke="rgb(var(--bg))" strokeWidth="2" />)}
        <circle cx={fx} cy={y(row.forecast)} r="5" fill="rgb(var(--bg))" stroke="rgb(var(--accent-ink))" strokeWidth="2.4" />

        {years.map((yr, i) => (
          <text key={yr} x={x(yr)} y={H - 8} textAnchor={yr === forYear ? 'end' : i === 0 ? 'start' : 'middle'} fontSize="11" fontWeight={yr === forYear ? 700 : 400} fill={yr === forYear ? 'rgb(var(--accent-ink))' : 'rgb(var(--ink3))'}>
            {fy(yr)}
          </text>
        ))}
      </svg>
      <table className="sr-only-table">
        <caption>{row.label} by year</caption>
        <thead><tr><th scope="col">Year</th><th scope="col">Value</th></tr></thead>
        <tbody>
          {pts.map((p) => <tr key={p.year}><th scope="row">{fy(p.year)}</th><td>{exact(p.value, currency)}</td></tr>)}
          <tr><th scope="row">{fy(forYear)} forecast</th><td>{exact(row.forecast, currency)}</td></tr>
          {row.low != null && row.high != null && <tr><th scope="row">80% range</th><td>{exact(row.low, currency)} to {exact(row.high, currency)}</td></tr>}
        </tbody>
      </table>
    </div>
  );
}
