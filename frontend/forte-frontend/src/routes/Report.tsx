import { useCallback, useEffect, useState } from 'react';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import { ArrowRight, BarChart3, FlaskConical, Rocket, TriangleAlert, X } from 'lucide-react';
import { api } from '../api';
import { ChecksStrip } from '../components/ChecksStrip';
import { MissingForm } from '../components/MissingForm';
import { RagSection } from '../components/RagSection';
import { SourcePanel, type PanelTarget } from '../components/SourcePanel';
import { OriginLegend, StatementGroup } from '../components/StatementTiles';
import { ZHero } from '../components/ZHero';
import { fy, money, unitLabel } from '../lib/format';
import { useInterval, useTitle } from '../lib/hooks';
import { readForcedZone, zoneKey } from '../lib/zone';
import { useJob, useUi } from '../store/useJob';
import type { Line, Quote, Report as ReportT } from '../types/report';

function Band({ r }: { r: ReportT }) {
  const c = r.company;
  const [dismissed, setDismissed] = useState<Set<string>>(new Set());
  // dismissible, but they come back the next time the report is opened (state is not persisted)
  const notes = [...r.warnings.map((w) => ({ w, tone: 'warn' as const })), ...c.notes.map((w) => ({ w, tone: 'note' as const }))].filter((n) => !dismissed.has(n.w));
  return (
    <div className="zone-band">
      <div className="page py-8 sm:py-10">
        <div className="flex flex-wrap items-center gap-2">
          {r.sample && <span className="chip border-dashed text-ink"><FlaskConical size={14} aria-hidden /> Sample data</span>}
          <span className="chip text-ink">{c.sector}</span>
          <span className="chip text-ink" title={c.tierBasis}>{c.tier} revenue tier{c.revenueUsd != null ? `, ${money(c.revenueUsd, 'USD')}` : ''}</span>
          <span className="chip text-ink">{fy(c.fiscalYear)}</span>
          <span className="chip text-ink capitalize">{c.basis}</span>
        </div>
        <h1 className="mt-4 font-display text-[clamp(2rem,5.5vw,3.5rem)] font-semibold leading-[1.05]">{c.name}</h1>
        <p className="mt-2 text-sm text-ink2">{unitLabel(c.unit, c.currency)} &middot; shown below in full units &middot; from {r.sourceFile}</p>
        {r.sample && r.sampleNote && <p className="mt-3 max-w-prose70 text-sm text-ink2">{r.sampleNote}</p>}
        {notes.length > 0 && (
          <ul className="mt-4 space-y-2">
            {notes.map(({ w, tone }) => (
              <li key={w} className={`flex items-start gap-2.5 rounded-xl border px-3.5 py-2.5 text-sm ${tone === 'warn' ? 'border-amber/60 bg-amber/10' : 'border-line-strong bg-surface/60'}`}>
                <TriangleAlert size={16} className={`mt-0.5 shrink-0 ${tone === 'warn' ? 'text-amber' : 'text-ink3'}`} aria-hidden />
                <span className="min-w-0 flex-1">{w}</span>
                <button type="button" className="shrink-0 rounded p-1 text-ink3 hover:text-ink" onClick={() => setDismissed((s) => new Set(s).add(w))} aria-label="Dismiss this note"><X size={14} aria-hidden /></button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

function NextButtons({ jobId }: { jobId: string }) {
  const base = 'group flex h-full flex-col justify-between rounded-2xl border border-line-strong bg-surface p-5 transition-colors hover:bg-surface2 sm:p-6';
  return (
    <section aria-label="Next steps" className="grid gap-4 sm:grid-cols-2">
      <Link to={`/report/${jobId}/forecast`} className={`${base} hover:border-accent`} title="Forecast your numbers">
        <span className="flex items-center gap-3 font-display text-xl font-semibold"><Rocket size={22} className="text-accent-ink" aria-hidden /> Perform forecasting?</span>
        <span className="mt-3 flex items-end justify-between gap-3 text-ink2">Forecast your numbers <ArrowRight size={18} className="shrink-0 transition-transform group-hover:translate-x-1" aria-hidden /></span>
      </Link>
      <Link to={`/report/${jobId}/benchmark`} className={`${base} hover:border-accent`} title="How your company performs compared to other companies in your sector">
        <span className="flex items-center gap-3 font-display text-xl font-semibold"><BarChart3 size={22} className="text-accent-ink" aria-hidden /> Benchmark</span>
        <span className="mt-3 flex items-end justify-between gap-3 text-ink2">How your company performs compared to other companies in your sector <ArrowRight size={18} className="shrink-0 transition-transform group-hover:translate-x-1" aria-hidden /></span>
      </Link>
    </section>
  );
}

export default function Report() {
  const { jobId = '' } = useParams();
  const nav = useNavigate();
  const loc = useLocation();
  const { report, loading, error, loadReport, setRag, retryRag, lastManualNote } = useJob();
  const setZone = useUi((s) => s.setZone);
  const [target, setTarget] = useState<PanelTarget | null>(null);
  useTitle(report?.company.name ?? 'Report');

  // open the dashboard once the numbers are ready; a job that is still reading tables goes back to the progress screen
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const s = await api.getJob(jobId);
        if (!live) return;
        if (s.state === 'error') { useJob.getState().setPhase('error', s.error ?? s.message); return; }
        if (!s.extractionReady) { nav(`/analyzing/${jobId}`, { replace: true }); return; }
      } catch { /* the report call below reports the problem */ }
      if (live) void loadReport(jobId);
    })();
    return () => { live = false; };
  }, [jobId, loadReport, nav]);

  // zone colours for the header and band; ?zone= is a dev-only override
  const forced = readForcedZone(loc.search);
  const realZone = report ? zoneKey(report.zscore.zone) : null;
  useEffect(() => {
    setZone(forced ?? realZone, forced);
    return () => setZone(null, null);
  }, [forced, realZone, setZone]);

  // while explanations are still being written, poll the job and fill the section in place
  const ragBusy = report?.rag.status === 'running' || report?.rag.status === 'pending';
  const pollRag = useCallback(async () => {
    try {
      const s = await api.getJob(jobId);
      if (s.ragStatus === 'ready' || s.ragStatus === 'unavailable') {
        const fresh = await api.getReport(jobId);
        setRag(fresh.rag);
      }
    } catch { /* try again on the next tick */ }
  }, [jobId, setRag]);
  useInterval(pollRag, 2000, !!ragBusy);

  const open = useCallback((l: Line) => setTarget({ kind: 'line', line: l }), []);
  const viewQuote = useCallback((q: Quote, label: string) => setTarget({ kind: 'quote', quote: q, label }), []);
  const close = useCallback(() => setTarget(null), []);

  if (error && !report) {
    return (
      <div className="page py-16">
        <div className="card card-pad mx-auto max-w-xl" role="alert">
          <h1 className="font-display text-2xl font-semibold">This report could not be opened</h1>
          <p className="mt-3 flex items-start gap-2.5 text-ink2"><TriangleAlert size={18} className="mt-0.5 shrink-0 text-rose" aria-hidden /> {error}</p>
          <Link to="/upload" className="btn-primary mt-5">Try another file</Link>
        </div>
      </div>
    );
  }

  if (!report || loading) {
    return (
      <div className="page py-12" role="status" aria-label="Loading the report">
        <div className="skeleton h-8 w-56" /><div className="skeleton mt-4 h-14 w-3/4 max-w-xl" /><div className="skeleton mt-8 h-72 w-full" />
      </div>
    );
  }

  const c = report.company;
  const zone = forced ?? zoneKey(report.zscore.zone);
  const all = [...report.statements.balanceSheet, ...report.statements.income];

  return (
    <>
      <Band r={report} />
      <div className="page space-y-10 py-8 sm:space-y-12 sm:py-10">
        <ZHero z={report.zscore} zone={zone} year={c.fiscalYear} priorYear={c.priorYear} hasMissing={report.missingFields.length > 0} />
        <MissingForm fields={report.missingFields} year={c.fiscalYear} priorYear={c.priorYear} />

        <section aria-labelledby="nums-h" className="space-y-6">
          <div>
            <h2 id="nums-h" className="font-display text-2xl font-semibold sm:text-3xl">Extracted numbers</h2>
            <p className="prose-body mt-1.5 text-sm">Select any number to see the page it came from and how it was read.</p>
            <div className="mt-2"><OriginLegend lines={all} /></div>
          </div>
          <StatementGroup title="Balance sheet" lines={report.statements.balanceSheet} currency={c.currency} year={c.fiscalYear} priorYear={c.priorYear} onOpen={open} />
          <StatementGroup title="Income statement" lines={report.statements.income} currency={c.currency} year={c.fiscalYear} priorYear={c.priorYear} onOpen={open} />
        </section>

        <ChecksStrip checks={report.checks} note={lastManualNote} />

        <RagSection rag={report.rag} currency={c.currency} onViewQuote={viewQuote} onRetry={() => void retryRag()} />

        <NextButtons jobId={report.jobId} />
      </div>
      <SourcePanel target={target} report={report} onClose={close} />
    </>
  );
}
