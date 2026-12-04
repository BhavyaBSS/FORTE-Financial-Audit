import { useEffect, useRef, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { ExternalLink, PenLine, TriangleAlert, X } from 'lucide-react';
import { api, USE_MOCK } from '../api';
import { ManualEntry } from './ManualEntry';
import { exact, fy } from '../lib/format';
import { ORIGIN } from '../lib/status';
import type { Line, Quote, Report } from '../types/report';

export type PanelTarget = { kind: 'line'; line: Line } | { kind: 'quote'; quote: Quote; label: string };

function useIsDesktop() {
  const [d, setD] = useState(() => window.matchMedia('(min-width: 768px)').matches);
  useEffect(() => {
    const mq = window.matchMedia('(min-width: 768px)');
    const on = () => setD(mq.matches);
    mq.addEventListener('change', on);
    return () => mq.removeEventListener('change', on);
  }, []);
  return d;
}

function PageImage({ report, page }: { report: Report; page: number }) {
  const [state, setState] = useState<'loading' | 'ok' | 'error'>('loading');
  // In demo mode only a few pages ship as images; say so instead of showing a broken picture.
  const unavailable = USE_MOCK && !report.pagesAvailable.includes(page);
  const src = api.pageImageUrl(report.jobId, page);
  useEffect(() => setState('loading'), [src]);
  if (unavailable) {
    return <p className="rounded-xl border border-dashed border-line-strong p-5 text-center text-sm text-ink2">Page image unavailable in demo</p>;
  }
  return (
    <div>
      {state === 'loading' && <div className="skeleton aspect-[723/935] w-full" aria-label="Loading page image" />}
      {state === 'error' && <p className="rounded-xl border border-dashed border-line-strong p-5 text-center text-sm text-ink2">The page image could not be loaded.</p>}
      <img
        src={src}
        alt={`PDF page ${page} of ${report.sourceFile}`}
        className={`w-full rounded-lg border border-line bg-white ${state === 'ok' ? 'block' : 'hidden'}`}
        onLoad={() => setState('ok')}
        onError={() => setState('error')}
      />
      <a href={src} target="_blank" rel="noreferrer" className="mt-2 inline-flex items-center gap-1.5 text-sm text-accent-ink underline underline-offset-4">
        Open full size <ExternalLink size={14} aria-hidden />
      </a>
    </div>
  );
}

interface Props {
  target: PanelTarget | null;
  report: Report;
  onClose: () => void;
}

/** Side drawer on desktop, bottom sheet on phones. Traps focus, closes on Esc, returns focus to what opened it. */
export function SourcePanel({ target, report, onClose }: Props) {
  const desktop = useIsDesktop();
  const panel = useRef<HTMLDivElement>(null);
  const opener = useRef<Element | null>(null);
  const [correcting, setCorrecting] = useState(false);

  useEffect(() => {
    if (!target) return;
    opener.current = document.activeElement;
    setCorrecting(false);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const t = setTimeout(() => panel.current?.querySelector<HTMLElement>('[data-close]')?.focus(), 30);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.stopPropagation(); onClose(); return; }
      if (e.key !== 'Tab' || !panel.current) return;
      const f = [...panel.current.querySelectorAll<HTMLElement>('a[href],button:not([disabled]),input:not([disabled]),select,textarea,[tabindex]:not([tabindex="-1"])')].filter((el) => el.offsetParent !== null);
      if (!f.length) return;
      const first = f[0];
      const last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', onKey, true);
    return () => {
      clearTimeout(t);
      document.body.style.overflow = prevOverflow;
      document.removeEventListener('keydown', onKey, true);
      (opener.current as HTMLElement | null)?.focus?.();
    };
  }, [target, onClose]);

  const cur = report.company.currency;
  const kindLine = target?.kind === 'line' ? target.line : null;
  // keep the line live: after a correction the tile (and this panel) show the new value
  const live = kindLine ? [...report.statements.balanceSheet, ...report.statements.income].find((l) => l.key === kindLine.key) ?? kindLine : null;

  return (
    <AnimatePresence>
      {target && (
        <div className="fixed inset-0 z-50">
          <motion.div className="absolute inset-0 bg-black/60" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} onClick={onClose} aria-hidden />
          <motion.div
            ref={panel}
            role="dialog"
            aria-modal="true"
            aria-labelledby="src-h"
            className="absolute bottom-0 left-0 right-0 flex max-h-[88vh] flex-col rounded-t-2xl border border-line-strong bg-surface md:bottom-0 md:left-auto md:top-0 md:max-h-none md:w-[30rem] md:rounded-l-2xl md:rounded-tr-none"
            initial={desktop ? { x: 40, opacity: 0 } : { y: 60, opacity: 0 }}
            animate={{ x: 0, y: 0, opacity: 1 }}
            exit={desktop ? { x: 40, opacity: 0 } : { y: 60, opacity: 0 }}
            transition={{ duration: 0.22, ease: 'easeOut' }}
          >
            <div className="flex items-start justify-between gap-3 border-b border-line p-4">
              <div className="min-w-0">
                <p className="label">{target.kind === 'line' ? 'Where this number came from' : 'Quote from the report'}</p>
                <h2 id="src-h" className="mt-1 font-display text-xl font-semibold">{live ? live.label : target.kind === 'quote' ? target.label : ''}</h2>
              </div>
              <button type="button" data-close className="btn-quiet shrink-0" onClick={onClose} aria-label="Close panel"><X size={18} aria-hidden /> Close</button>
            </div>

            <div className="flex-1 space-y-5 overflow-y-auto p-4">
              {live && (
                <>
                  <dl className="num grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-[15px]">
                    <dt className="text-ink3">{fy(report.company.fiscalYear)}</dt><dd className="text-right font-semibold">{exact(live.current, cur)}</dd>
                    <dt className="text-ink3">{fy(report.company.priorYear)}</dt><dd className="text-right">{exact(live.prior, cur)}</dd>
                    {live.older != null && (<><dt className="text-ink3">{fy(report.company.priorYear - 1)}</dt><dd className="text-right">{exact(live.older, cur)}</dd></>)}
                  </dl>
                  <p className="-mt-3 text-[13px] text-ink3">Full currency units. The report prints {report.company.unit === 'units' ? 'whole units' : report.company.unit}.</p>

                  <div className="rounded-xl border-l-2 border-accent-ink bg-surface2 p-3.5">
                    <p className="text-sm text-ink3">Look for the row labelled:</p>
                    <p className="mt-0.5 font-semibold italic">{live.sourceLabel ?? 'No printed row. This value was not read from a single row.'}</p>
                    <p className="mt-1.5 text-[13px] text-ink3">{live.page != null ? `PDF page ${live.page}` : 'No page'}</p>
                  </div>

                  <div>
                    <p className="label">Origin</p>
                    <p className="mt-1 font-semibold">{ORIGIN[live.origin].short}</p>
                    <p className="prose-body mt-0.5 text-sm">{ORIGIN[live.origin].long}</p>
                    {report.sample && <p className="mt-1.5 text-[13px] text-ink3">In the sample, origin tags are illustrative.</p>}
                    {live.status === 'check' && (
                      <p className="mt-3 flex items-start gap-2 rounded-xl border border-amber/50 bg-amber/10 p-3 text-sm"><TriangleAlert size={16} className="mt-0.5 shrink-0 text-amber" aria-hidden /> Readers disagreed; please confirm this value.</p>
                    )}
                    {live.status === 'missing' && <p className="mt-3 text-sm text-amber">This line was not found in the statements.</p>}
                  </div>

                  <div>
                    {!correcting ? (
                      <button type="button" className="btn-ghost" onClick={() => setCorrecting(true)}><PenLine size={16} aria-hidden /> Correct this value</button>
                    ) : (
                      <div className="rounded-xl border border-line bg-bg p-3.5">
                        <p className="mb-3 text-sm text-ink2">Type the number as printed in the report. The checks and score update from the server&rsquo;s answer.</p>
                        <ManualEntry field={live.key} label={live.label} year={report.company.fiscalYear} priorYear={report.company.priorYear} onDone={() => undefined} />
                      </div>
                    )}
                  </div>
                </>
              )}

              {target.kind === 'quote' && (
                <>
                  <div className="rounded-xl border-l-2 border-accent-ink bg-surface2 p-3.5">
                    <p className="text-sm text-ink3">Look for this passage:</p>
                    <p className="mt-1 max-w-prose70 text-[15px] italic">&ldquo;{target.quote.text}&rdquo;</p>
                    <p className="mt-2 text-[13px] text-ink3">PDF page {target.quote.page} &middot; {target.quote.section}</p>
                  </div>
                  <p className="text-sm text-ink2">
                    {target.quote.verification === 'verified'
                      ? 'The code found this text word-for-word on the page.'
                      : 'Added by the checker: the explanation used a figure from this sentence, so FORTE cited it automatically. The text is on the page word-for-word.'}
                  </p>
                </>
              )}

              {(live?.page ?? (target.kind === 'quote' ? target.quote.page : null)) != null && (
                <PageImage report={report} page={(live?.page ?? (target.kind === 'quote' ? target.quote.page : 0)) as number} />
              )}
              {live && live.page == null && <p className="rounded-xl border border-dashed border-line-strong p-5 text-center text-sm text-ink2">No page to show for this line.</p>}
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
