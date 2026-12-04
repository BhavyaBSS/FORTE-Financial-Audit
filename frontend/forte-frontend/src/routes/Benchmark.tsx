import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ArrowLeft, Info, Loader2, TriangleAlert } from 'lucide-react';
import { api } from '../api';
import { MetricBar } from '../components/MetricBar';
import { useTitle } from '../lib/hooks';
import { useReport } from '../lib/useReport';
import type { Benchmark as BenchmarkT } from '../types/report';

const TIERS = ['Low', 'Mid', 'High'] as const;
const TIER_HELP: Record<(typeof TIERS)[number], string> = { Low: 'under $70M revenue', Mid: '$70M to $750M', High: '$750M and above' };

export default function Benchmark() {
  const { jobId = '' } = useParams();
  const { report, error } = useReport(jobId);
  useTitle('Benchmark');
  const [bm, setBm] = useState<BenchmarkT | null>(null);
  const [sector, setSector] = useState<string | undefined>();
  const [tier, setTier] = useState<(typeof TIERS)[number] | undefined>();
  const [busy, setBusy] = useState(true);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    setBusy(true);
    setErr(null);
    api.getBenchmark(jobId, { sector, tier })
      .then((b) => { if (live) setBm(b); })
      .catch((e: unknown) => { if (live) setErr(e instanceof Error ? e.message : 'The benchmark could not be loaded.'); })
      .finally(() => { if (live) setBusy(false); });
    return () => { live = false; };
  }, [jobId, sector, tier]);

  const back = (
    <Link to={`/report/${jobId}`} className="btn-quiet -ml-3"><ArrowLeft size={16} aria-hidden /> Back to the dashboard</Link>
  );

  if (error && !report) {
    return <div className="page py-12" role="alert"><p className="card card-pad max-w-xl">{error}</p><div className="mt-4">{back}</div></div>;
  }

  const company = report?.company;
  const needs = !!company?.needsSectorConfirmation && sector === undefined;
  const reliability = bm && bm.peerCount >= 8 ? 'reasonable' : 'indicative';

  return (
    <div className="page space-y-8 py-8 sm:py-10">
      <div>
        {back}
        <h1 className="mt-3 font-display text-[clamp(1.9rem,5vw,3rem)] font-semibold leading-tight">How do you compare with similar companies?</h1>
        <p className="prose-body mt-2 max-w-prose70 text-ink2">
          {company ? `${company.name} against peers in the same sector and revenue tier. ` : ''}Higher is better for some ratios and lower for others, so the bars are not coloured good or bad. This page shows where you sit, not a verdict.
        </p>
      </div>

      {needs && (
        <div className="flex items-start gap-3 rounded-xl border border-amber/60 bg-amber/10 px-4 py-3 text-sm" role="note">
          <TriangleAlert size={18} className="mt-0.5 shrink-0 text-amber" aria-hidden />
          <p><span className="font-semibold">Please confirm the sector.</span> FORTE guessed <span className="font-semibold">{company?.sector}</span> from the report. Pick the right one below if that is wrong.</p>
        </div>
      )}

      <form className="card card-pad grid gap-4 sm:grid-cols-2" onSubmit={(e) => e.preventDefault()} aria-label="Choose peers">
        <label className="block">
          <span className="label">Sector</span>
          <select
            className="mt-1.5 h-11 w-full rounded-lg border border-line-strong bg-surface2 px-3 text-ink"
            value={sector ?? bm?.sector ?? ''}
            onChange={(e) => setSector(e.target.value)}
            disabled={!bm}
          >
            {(bm?.availableSectors ?? []).map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label className="block">
          <span className="label">Revenue tier</span>
          <select
            className="mt-1.5 h-11 w-full rounded-lg border border-line-strong bg-surface2 px-3 text-ink"
            value={tier ?? bm?.tier ?? ''}
            onChange={(e) => setTier(e.target.value as (typeof TIERS)[number])}
            disabled={!bm}
          >
            {TIERS.map((t) => <option key={t} value={t}>{t} ({TIER_HELP[t]})</option>)}
          </select>
        </label>
      </form>

      {busy && !bm && (
        <div role="status" className="flex items-center gap-2.5 text-ink2"><Loader2 size={18} className="animate-spin" aria-hidden /> Loading peers...</div>
      )}
      {err && <p className="card card-pad flex items-start gap-2.5" role="alert"><TriangleAlert size={18} className="mt-0.5 shrink-0 text-rose" aria-hidden /> {err}</p>}

      {bm && (
        <div className={busy ? 'opacity-60 transition-opacity' : 'transition-opacity'} aria-busy={busy}>
          <section aria-labelledby="peers-h" className="card card-pad">
            <h2 id="peers-h" className="font-display text-xl font-semibold">Who is in the comparison</h2>
            <p className="num mt-2 text-[15px]">
              <span className="font-semibold">{bm.peerCount} peer{bm.peerCount === 1 ? '' : 's'}</span> in {bm.sector}, {bm.tier} tier.{' '}
              <span className="chip ml-1 align-middle text-ink2">{reliability === 'reasonable' ? 'Reasonable sample (8+)' : 'Indicative only (3 to 7)'}</span>
            </p>
            <p className="prose-body mt-2 text-sm">{bm.basis}</p>
            {bm.peerNames.length > 0 && (
              <ul className="mt-3 flex flex-wrap gap-2" aria-label="Peer companies">
                {bm.peerNames.map((n) => <li key={n} className="chip text-ink2">{n}</li>)}
              </ul>
            )}
            {bm.adjacentPeers.length > 0 && (
              <p className="mt-3 text-[13px] text-ink3">Also counted from the neighbouring tier: {bm.adjacentPeers.join(', ')}.</p>
            )}
            {bm.caveat && (
              <p className="mt-4 flex items-start gap-2.5 rounded-lg border border-line-strong bg-surface2 px-3 py-2.5 text-sm text-ink">
                <Info size={16} className="mt-0.5 shrink-0 text-accent-ink" aria-hidden /> {bm.caveat}
              </p>
            )}
            {bm.warnings.length > 0 && (
              <ul className="mt-3 space-y-1.5">
                {bm.warnings.map((w) => <li key={w} className="flex items-start gap-2 text-[13px] text-amber"><TriangleAlert size={14} className="mt-0.5 shrink-0" aria-hidden /> {w}</li>)}
              </ul>
            )}
          </section>

          {bm.message ? (
            <p className="card card-pad mt-6 flex items-start gap-2.5" role="status"><Info size={18} className="mt-0.5 shrink-0 text-accent-ink" aria-hidden /> {bm.message}</p>
          ) : (
            <section aria-labelledby="ratios-h" className="mt-6">
              <h2 id="ratios-h" className="font-display text-xl font-semibold">Ratio by ratio</h2>
              <p className="mt-1 text-sm text-ink3">Bright bar: your company. Muted bar: peer median. Line: lowest to highest peer.</p>
              <div className="mt-4 grid grid-cols-[minmax(0,1fr)] gap-4 md:grid-cols-2">
                {bm.metrics.map((m) => <MetricBar key={m.key} m={m} />)}
              </div>
            </section>
          )}
        </div>
      )}

      <div>{back}</div>
    </div>
  );
}
