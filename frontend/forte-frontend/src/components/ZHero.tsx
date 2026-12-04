import { useState } from 'react';
import { ArrowDownRight, ArrowRight, ArrowUpRight, Info } from 'lucide-react';
import { ZGauge } from './ZGauge';
import { ZoneChip, ZoneIcon } from './ZoneIcon';
import { useCountUp } from '../lib/hooks';
import { fy, num, signedNum } from '../lib/format';
import { ZONES } from '../lib/zone';
import type { ZoneKey, ZScore } from '../types/report';

interface Props {
  z: ZScore;
  /** the zone to display (a dev ?zone= preview can override the data) */
  zone: ZoneKey;
  year: number;
  priorYear: number;
  hasMissing: boolean;
}

export function ZHero({ z, zone, year, priorYear, hasMissing }: Props) {
  const [showApprox, setShowApprox] = useState(false);
  const shown = useCountUp(z.value);
  const incomplete = z.value == null;
  const reason = z.withheldReason ?? z.notApplicableReason;
  const delta = z.value != null && z.priorValue != null ? z.value - z.priorValue : null;
  const Arrow = delta == null ? ArrowRight : delta > 0.005 ? ArrowUpRight : delta < -0.005 ? ArrowDownRight : ArrowRight;
  const word = delta == null ? '' : delta > 0.005 ? 'up' : delta < -0.005 ? 'down' : 'unchanged';
  const m = ZONES[zone];

  return (
    <section aria-labelledby="zhero-h" className="card card-pad">
      <div className="grid gap-6 lg:grid-cols-[minmax(0,17rem)_minmax(0,1fr)] lg:gap-10">
        <div>
          <h2 id="zhero-h" className="label">Financial health &middot; Altman Z&Prime;</h2>
          {incomplete ? (
            <div className="mt-3">
              <p className="flex items-center gap-2.5 font-display text-4xl font-semibold text-zone" data-zone="unknown"><ZoneIcon icon="dashed" size={32} /> Incomplete</p>
              <p className="mt-3 max-w-prose70 text-ink2">{reason ?? 'The inputs for the score were not all found.'}</p>
              {hasMissing && <a href="#missing" className="mt-3 inline-block text-accent-ink underline underline-offset-4">Fill in the missing lines</a>}
            </div>
          ) : (
            <>
              <p className="num mt-2 font-display text-[clamp(4rem,9vw,5.5rem)] font-semibold leading-none tracking-tight" aria-label={`Z double prime ${num(z.value)}`}>{num(shown)}</p>
              <div className="mt-4 flex flex-wrap items-center gap-2">
                <ZoneChip zone={zone} className="text-base" />
                <span className="text-sm text-ink3">{m.blurb}</span>
                {z.approximations.length > 0 && (
                  <button type="button" onClick={() => setShowApprox((v) => !v)} aria-expanded={showApprox} className="chip border-amber/60 text-amber hover:bg-amber/10">
                    <Info size={14} aria-hidden /> approx.
                  </button>
                )}
              </div>
              {showApprox && (
                <ul className="mt-3 space-y-1.5 rounded-xl border border-amber/40 bg-amber/10 p-3 text-sm text-ink" role="region" aria-label="Why this score is approximate">
                  {z.approximations.map((a) => <li key={a}>{a}</li>)}
                </ul>
              )}
              {z.priorValue != null && (
                <p className="num mt-4 flex flex-wrap items-center gap-x-2 text-ink2">
                  <span>{fy(priorYear)}: <span className="font-semibold text-ink">{num(z.priorValue)}</span></span>
                  {z.priorZone && <span className="text-ink3">({ZONES[z.priorZone].label})</span>}
                  {delta != null && <span className="inline-flex items-center gap-1 text-ink2"><Arrow size={16} aria-hidden /> {word}{word !== 'unchanged' ? ` ${num(Math.abs(delta))}` : ''}</span>}
                </p>
              )}
            </>
          )}
        </div>

        <div className="min-w-0">
          <ZGauge value={z.value} priorValue={z.priorValue} />
          <p className="mt-1 flex flex-wrap items-center gap-x-5 gap-y-1 text-[13px] text-ink3">
            <span className="inline-flex items-center gap-1.5"><span className="inline-block h-3 w-3 rounded-full bg-ink" aria-hidden /> {fy(year)}</span>
            {z.priorValue != null && <span className="inline-flex items-center gap-1.5"><span className="inline-block h-3 w-3 rounded-full border-2 border-ink bg-bg" aria-hidden /> {fy(priorYear)}</span>}
            <span>Thresholds at 1.1 and 2.6</span>
          </p>

          {z.components.length > 0 && (
            <>
              <ul className="mt-5 grid grid-cols-2 gap-3 xl:grid-cols-4">
                {z.components.map((c) => (
                  <li key={c.key} className="rounded-xl border border-line bg-surface2 p-3">
                    <p className="text-[13px] leading-snug text-ink2"><span className="font-mono text-ink3">{c.key.toUpperCase()}</span> {c.label}</p>
                    <p className="num mt-1.5 font-display text-xl font-semibold">{num(c.value, 3)}</p>
                    <p className="num mt-0.5 text-[13px] text-ink3">&times; {c.weight} = <span className="text-ink2">{signedNum(c.contribution, 3)}</span></p>
                  </li>
                ))}
              </ul>
              <p className="mt-3 text-[13px] text-ink3">Z&Prime; = 6.56&middot;X1 + 3.26&middot;X2 + 6.72&middot;X3 + 1.05&middot;X4. A published formula, not AI. The four contributions add up to the score.</p>
            </>
          )}
        </div>
      </div>
    </section>
  );
}
