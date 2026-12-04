import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ArrowLeft, BarChart3, ChevronDown, Info, Loader2, TriangleAlert } from 'lucide-react';
import { api } from '../api';
import { ForecastChart } from '../components/ForecastChart';
import { exact, fy, money, pct, signedPct } from '../lib/format';
import { useTitle } from '../lib/hooks';
import { useReport } from '../lib/useReport';
import type { Forecast as ForecastT, ForecastRow } from '../types/report';

/** skill 0.06 = 6% smaller errors than "same as last year". 3% or less is only a modest edge. */
function reliability(r: ForecastRow): { text: string; modest: boolean } {
  if (r.derived || r.skillVsLastYear == null) return { text: 'Derived, no own test', modest: false };
  if (r.skillVsLastYear <= 0.03) return { text: `Modest edge over a naive guess (${pct(r.skillVsLastYear, 0)})`, modest: true };
  return { text: `Beats last year by ${pct(r.skillVsLastYear, 0)}`, modest: false };
}

function Range({ r, currency }: { r: ForecastRow; currency: string }) {
  if (r.low == null || r.high == null) return <span className="text-ink3">no range</span>;
  return <span title={`${exact(r.low, currency)} to ${exact(r.high, currency)}`}>{money(r.low, currency)} to {money(r.high, currency)}</span>;
}

export default function Forecast() {
  const { jobId = '' } = useParams();
  const { report, error } = useReport(jobId);
  useTitle('Forecast');
  const [fc, setFc] = useState<ForecastT | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [how, setHow] = useState(false);

  useEffect(() => {
    let live = true;
    api.getForecast(jobId)
      .then((f) => { if (live) setFc(f); })
      .catch((e: unknown) => { if (live) setErr(e instanceof Error ? e.message : 'The forecast could not be loaded.'); });
    return () => { live = false; };
  }, [jobId]);

  const back = <Link to={`/report/${jobId}`} className="btn-quiet -ml-3"><ArrowLeft size={16} aria-hidden /> Back to the dashboard</Link>;

  if (error && !report) return <div className="page py-12" role="alert"><p className="card card-pad max-w-xl">{error}</p><div className="mt-4">{back}</div></div>;

  const currency = fc?.currency ?? report?.company.currency ?? 'USD';

  return (
    <div className="page space-y-8 py-8 sm:py-10">
      <div>
        {back}
        <h1 className="mt-3 font-display text-[clamp(1.9rem,5vw,3rem)] font-semibold leading-tight">What might next year look like?</h1>
        <p className="prose-body mt-2 max-w-prose70 text-ink2">
          A statistical estimate{report ? ` for ${report.company.name}` : ''}, learned from thousands of past company-years. It is not what the company has said, and it is not advice.
        </p>
      </div>

      {!fc && !err && <div role="status" className="flex items-center gap-2.5 text-ink2"><Loader2 size={18} className="animate-spin" aria-hidden /> Preparing the forecast...</div>}
      {err && <p className="card card-pad flex items-start gap-2.5" role="alert"><TriangleAlert size={18} className="mt-0.5 shrink-0 text-rose" aria-hidden /> {err}</p>}

      {fc?.withheldReason && (
        <div className="card card-pad flex items-start gap-3" role="status">
          <TriangleAlert size={20} className="mt-0.5 shrink-0 text-amber" aria-hidden />
          <div>
            <h2 className="font-display text-xl font-semibold">No forecast for this report</h2>
            <p className="prose-body mt-1">{fc.withheldReason}</p>
            <div className="mt-4 flex flex-wrap gap-3">{back}</div>
          </div>
        </div>
      )}

      {fc && !fc.withheldReason && (
        <>
          <p className="flex items-start gap-2.5 rounded-xl border border-line-strong bg-surface px-4 py-3 text-[15px]" role="note">
            <Info size={18} className="mt-0.5 shrink-0 text-accent-ink" aria-hidden />
            <span><span className="font-semibold">Ranges, not promises:</span> the real number lands outside the 80% range about one time in five.</span>
          </p>

          <section aria-labelledby="tbl-h">
            <h2 id="tbl-h" className="font-display text-2xl font-semibold">{fy(fc.forYear)} at a glance</h2>

            <div className="mt-4 hidden overflow-hidden rounded-2xl border border-line md:block">
              <table className="num w-full text-left text-[15px]">
                <caption className="sr-only">Forecast for {fy(fc.forYear)} with 80% ranges</caption>
                <thead className="bg-surface2 text-[13px] text-ink3">
                  <tr>
                    <th scope="col" className="px-4 py-3 font-medium">Item</th>
                    <th scope="col" className="px-4 py-3 text-right font-medium">Last actual</th>
                    <th scope="col" className="px-4 py-3 text-right font-medium">{fy(fc.forYear)} forecast</th>
                    <th scope="col" className="px-4 py-3 text-right font-medium">Change</th>
                    <th scope="col" className="px-4 py-3 font-medium">80% range</th>
                    <th scope="col" className="px-4 py-3 font-medium">Reliability</th>
                  </tr>
                </thead>
                <tbody>
                  {fc.rows.map((r) => {
                    const rel = reliability(r);
                    return (
                      <tr key={r.key} className="border-t border-line align-top">
                        <th scope="row" className="px-4 py-3 font-semibold">
                          {r.label}
                          {r.derived && <span className="chip ml-2 align-middle text-ink2">derived</span>}
                        </th>
                        <td className="px-4 py-3 text-right text-ink2" title={exact(r.lastActual, currency)}>{money(r.lastActual, currency)}</td>
                        <td className="px-4 py-3 text-right font-semibold" title={exact(r.forecast, currency)}>{money(r.forecast, currency)}</td>
                        <td className="px-4 py-3 text-right">{signedPct(r.changePct)}</td>
                        <td className="px-4 py-3 text-ink2"><Range r={r} currency={currency} /></td>
                        <td className={`px-4 py-3 ${rel.modest ? 'text-amber' : 'text-ink2'}`}>{rel.text}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <ul className="mt-4 space-y-3 md:hidden">
              {fc.rows.map((r) => {
                const rel = reliability(r);
                return (
                  <li key={r.key} className="card card-pad">
                    <div className="flex items-start justify-between gap-2">
                      <h3 className="font-display text-lg font-semibold">{r.label}</h3>
                      {r.derived && <span className="chip text-ink2">derived</span>}
                    </div>
                    <dl className="num mt-3 grid grid-cols-2 gap-x-4 gap-y-2.5 text-[15px]">
                      <div><dt className="text-[13px] text-ink3">Last actual</dt><dd>{money(r.lastActual, currency)}</dd></div>
                      <div><dt className="text-[13px] text-ink3">{fy(fc.forYear)} forecast</dt><dd className="font-semibold">{money(r.forecast, currency)}</dd></div>
                      <div><dt className="text-[13px] text-ink3">Change</dt><dd>{signedPct(r.changePct)}</dd></div>
                      <div><dt className="text-[13px] text-ink3">80% range</dt><dd><Range r={r} currency={currency} /></dd></div>
                    </dl>
                    <p className={`mt-3 text-[13px] ${rel.modest ? 'text-amber' : 'text-ink2'}`}>{rel.text}</p>
                  </li>
                );
              })}
            </ul>
            {fc.rows.some((r) => r.note) && (
              <ul className="mt-3 space-y-1 text-[13px] text-ink3">
                {fc.rows.filter((r) => r.note).map((r) => <li key={r.key}><span className="font-semibold text-ink2">{r.label}:</span> {r.note}</li>)}
              </ul>
            )}
          </section>

          <section aria-labelledby="ch-h">
            <h2 id="ch-h" className="font-display text-2xl font-semibold">Each item over time</h2>
            <p className="mt-1 text-sm text-ink3">Solid line: reported. Dashed line and ring: forecast. Shaded bar: the 80% range, for the forecast year only.</p>
            <div className="mt-4 grid grid-cols-[minmax(0,1fr)] gap-4 md:grid-cols-2">
              {fc.rows.map((r) => (
                <article key={r.key} className="card card-pad" aria-labelledby={`fc-${r.key}`}>
                  <h3 id={`fc-${r.key}`} className="font-display text-lg font-semibold">{r.label}</h3>
                  <div className="mt-2"><ForecastChart row={r} forYear={fc.forYear} currency={currency} /></div>
                </article>
              ))}
            </div>
          </section>

          {fc.scorecard.length > 0 && (
            <section aria-labelledby="sc-h" className="card card-pad">
              <h2 id="sc-h" className="font-display text-2xl font-semibold">How well has this method done?</h2>
              <p className="mt-1 text-sm text-ink2">Tested by predicting FY2024 from earlier years only.</p>
              <div className="mt-5 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {fc.scorecard.map((s) => (
                  <div key={s.key} className="rounded-xl border border-line bg-surface2 p-4">
                    <h3 className="font-semibold">{s.label} <span className="num text-[13px] font-normal text-ink3">({s.n.toLocaleString('en-US')} companies)</span></h3>
                    <dl className="num mt-3 space-y-2 text-[14px]">
                      <div><dt className="inline font-semibold">{pct(s.beatsNaive, 0)}</dt> <dd className="inline text-ink2">smaller errors than &ldquo;same as last year&rdquo;</dd></div>
                      <div><dt className="inline font-semibold">{pct(s.directionRight, 0)}</dt> <dd className="inline text-ink2">of the time it called up or down correctly</dd></div>
                      <div><dt className="inline font-semibold">{pct(s.rangeHolds, 0)}</dt> <dd className="inline text-ink2">of the time the real value fell inside the 80% range</dd></div>
                    </dl>
                  </div>
                ))}
              </div>
            </section>
          )}

          <section>
            <button type="button" className="flex w-full items-center justify-between gap-3 rounded-2xl border border-line bg-surface px-5 py-4 text-left font-display text-lg font-semibold" aria-expanded={how} aria-controls="how-body" onClick={() => setHow((v) => !v)}>
              How this works
              <ChevronDown size={20} className={`shrink-0 transition-transform ${how ? 'rotate-180' : ''}`} aria-hidden />
            </button>
            {how && <p id="how-body" className="prose-body mt-3 max-w-prose70 px-1">{fc.methodNote}</p>}
          </section>

          <div className="flex flex-wrap gap-3">
            <Link to={`/report/${jobId}`} className="btn-ghost"><ArrowLeft size={16} aria-hidden /> Back to the dashboard</Link>
            <Link to={`/report/${jobId}/benchmark`} className="btn-ghost"><BarChart3 size={16} aria-hidden /> Benchmark</Link>
          </div>
        </>
      )}
    </div>
  );
}
