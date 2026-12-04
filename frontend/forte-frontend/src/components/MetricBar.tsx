import { useWidth } from '../lib/hooks';
import { pct, ratio } from '../lib/format';
import type { BenchmarkMetric } from '../types/report';

const POSITION = { above: 'Above peers', within: 'Within the peer range', below: 'Below peers' } as const;

/**
 * One compact chart per ratio: your company vs the peer median, with the peer range as a whisker.
 * Colours encode ROLE (company = bright, peers = muted), never good/bad: for liabilities / equity higher is worse, for margins it is better.
 * Drawn in real pixels; negative values run left of a zero line.
 */
export function MetricBar({ m }: { m: BenchmarkMetric }) {
  const [ref, w] = useWidth<HTMLDivElement>(300);
  const fmt = (v: number) => (m.kind === 'pct' ? pct(v, 1) : ratio(v));
  const nums = [m.company, m.peerMedian, m.peerMin, m.peerMax].filter((v): v is number => v != null);
  let lo = Math.min(0, ...nums);
  let hi = Math.max(0, ...nums);
  if (hi === lo) hi = lo + 1;
  const labelRoom = 64;
  const x0 = 12 + (lo < 0 ? labelRoom : 0);
  const x1 = Math.max(x0 + 80, w - 12 - (hi > 0 ? labelRoom : 0));
  const x = (v: number) => x0 + ((v - lo) / (hi - lo)) * (x1 - x0);
  const zero = x(0);

  const bar = (v: number | null, y: number, fill: string, label: string, bold: boolean) => {
    if (v == null) return <text x={x0} y={y + 14} fontSize="12" fill="rgb(var(--ink3))">n/a</text>;
    const a = Math.min(zero, x(v));
    const b = Math.max(zero, x(v));
    const neg = v < 0;
    return (
      <g>
        <text x={Math.max(12, x0 - (lo < 0 ? 0 : 0))} y={y - 6} fontSize="12" fill="rgb(var(--ink2))">{label}</text>
        <rect x={a} y={y} width={Math.max(2, b - a)} height="20" rx="3" fill={fill} />
        <text x={neg ? a - 6 : b + 6} y={y + 15} textAnchor={neg ? 'end' : 'start'} fontSize="13" fontWeight={bold ? 700 : 500} fill="rgb(var(--ink))">{fmt(v)}</text>
      </g>
    );
  };

  const yPeer = 78;
  const whiskerY = yPeer + 36;
  const aria = `${m.label}: your company ${m.company == null ? 'not available' : fmt(m.company)}, peer median ${m.peerMedian == null ? 'not available' : fmt(m.peerMedian)}${m.peerMin != null && m.peerMax != null ? `, peer range ${fmt(m.peerMin)} to ${fmt(m.peerMax)}` : ''}.`;

  return (
    <article className="card card-pad" aria-labelledby={`bm-${m.key}`}>
      <div className="flex items-start justify-between gap-2">
        <h3 id={`bm-${m.key}`} className="font-display text-lg font-semibold">{m.label}</h3>
        {m.approx && <span className="chip border-amber/60 text-amber">approx.</span>}
      </div>
      <div ref={ref} className="mt-2 w-full">
        <svg width={w} height={132} role="img" aria-label={aria} className="block max-w-full">
          <line x1={zero} x2={zero} y1={10} y2={whiskerY + 10} stroke="rgb(var(--line-strong))" strokeWidth="1" />
          {bar(m.company, 22, 'rgb(var(--ink))', 'Your company', true)}
          {bar(m.peerMedian, yPeer, 'rgb(var(--ink3) / 0.8)', 'Peer median', false)}
          {m.peerMin != null && m.peerMax != null && (
            <g>
              <text x={x0} y={whiskerY - 10} fontSize="12" fill="rgb(var(--ink2))">Peer range</text>
            </g>
          )}
          {m.peerMin != null && m.peerMax != null && (
            <g stroke="rgb(var(--ink))" strokeWidth="1.8" strokeLinecap="round">
              <line x1={x(m.peerMin)} x2={x(m.peerMax)} y1={whiskerY} y2={whiskerY} />
              <line x1={x(m.peerMin)} x2={x(m.peerMin)} y1={whiskerY - 6} y2={whiskerY + 6} />
              <line x1={x(m.peerMax)} x2={x(m.peerMax)} y1={whiskerY - 6} y2={whiskerY + 6} />
            </g>
          )}
        </svg>
      </div>
      <p className="mt-1 text-[15px] font-semibold">
        {m.position ? POSITION[m.position] : 'No position'}
        {m.rank && <span className="num font-normal text-ink2"> &middot; ranks {m.rank}</span>}
      </p>
      <p className="num mt-1 text-[13px] text-ink3">
        {m.peerMin != null && m.peerMax != null ? `Peer range ${fmt(m.peerMin)} to ${fmt(m.peerMax)}. ` : ''}Based on {m.n} peer{m.n === 1 ? '' : 's'}, {m.reliability}.
      </p>
      <table className="sr-only-table">
        <caption>{m.label}</caption>
        <tbody>
          <tr><th scope="row">Your company</th><td>{m.company == null ? 'n/a' : fmt(m.company)}</td></tr>
          <tr><th scope="row">Peer median</th><td>{m.peerMedian == null ? 'n/a' : fmt(m.peerMedian)}</td></tr>
          <tr><th scope="row">Peer minimum</th><td>{m.peerMin == null ? 'n/a' : fmt(m.peerMin)}</td></tr>
          <tr><th scope="row">Peer maximum</th><td>{m.peerMax == null ? 'n/a' : fmt(m.peerMax)}</td></tr>
        </tbody>
      </table>
    </article>
  );
}
