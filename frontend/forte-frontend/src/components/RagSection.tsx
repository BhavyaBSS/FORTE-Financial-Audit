import { useState } from 'react';
import { CheckCircle2, Link2, Loader2, RefreshCw, TriangleAlert } from 'lucide-react';
import { StatusChip } from './StatusChip';
import { exact, fy, money, signedPct } from '../lib/format';
import { STATUS } from '../lib/status';
import type { Movement, Quote, Rag } from '../types/report';

const CLAMP = 340;

function QuoteBlock({ q, onView, label }: { q: Quote; onView: (q: Quote, label: string) => void; label: string }) {
  const [full, setFull] = useState(false);
  const long = q.text.length > CLAMP;
  const cause = q.role === 'cause';
  return (
    <blockquote className={`border-l-2 py-0.5 pl-3.5 ${cause ? 'border-accent-ink' : 'border-line-strong'}`}>
      <p className={`max-w-prose70 text-left text-[15px] leading-relaxed ${cause ? 'text-ink' : 'text-ink3'}`}>
        &ldquo;{long && !full ? `${q.text.slice(0, CLAMP).trimEnd()}…` : q.text}&rdquo;
      </p>
      {long && <button type="button" className="mt-1 text-[13px] text-accent-ink underline underline-offset-4" onClick={() => setFull((v) => !v)}>{full ? 'Show less' : 'Show full quote'}</button>}
      <footer className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-ink3">
        <span>p. {q.page} &middot; {q.section}</span>
        {q.verification === 'verified' ? (
          <span className="inline-flex items-center gap-1 text-mint"><CheckCircle2 size={13} aria-hidden /> verified word-for-word</span>
        ) : (
          <span className="inline-flex items-center gap-1 text-ink2"><Link2 size={13} aria-hidden /> auto-cited</span>
        )}
        {!cause && <span>{q.role === 'context' ? 'background' : 'other passage'}</span>}
        <button type="button" className="text-accent-ink underline underline-offset-4" onClick={() => onView(q, label)}>View page</button>
      </footer>
      {q.verification === 'verified-auto-cited' && <p className="mt-1 text-[13px] text-ink3">Cited by the checker because the explanation used a figure from this sentence.</p>}
    </blockquote>
  );
}

function MovementCard({ m, currency, onViewQuote }: { m: Movement; currency: string; onViewQuote: (q: Quote, label: string) => void }) {
  const [others, setOthers] = useState(false);
  const shown = m.quotes.filter((q) => q.role !== 'unrelated');
  const hidden = m.quotes.filter((q) => q.role === 'unrelated');
  const change = m.swing ?? signedPct(m.changePct);
  return (
    <article className="card card-pad" aria-labelledby={`mv-${m.metric}`}>
      <header className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="min-w-0">
          <h3 id={`mv-${m.metric}`} className="font-display text-xl font-semibold">{m.label}</h3>
          <p className="num mt-1 text-[15px] text-ink2">
            <span title={exact(m.prior, currency)}>{money(m.prior, currency)}</span> <span aria-label="to">&rarr;</span> <span title={exact(m.current, currency)} className="text-ink">{money(m.current, currency)}</span>
            <span className="ml-2 font-semibold text-ink">{change}</span>
            <span className="ml-2 text-ink3">{fy(m.fromYear)} to {fy(m.toYear)}</span>
          </p>
        </div>
        <StatusChip status={m.status} />
      </header>

      <div className={`mt-4 grid gap-5 ${m.quotes.length > 0 ? 'lg:grid-cols-[minmax(0,1fr)_minmax(0,1.05fr)] lg:gap-10' : ''}`}>
        <div>
          {m.explanation ? (
            <p className="prose-body text-ink">{m.explanation}</p>
          ) : (
            <p className="prose-body">{m.status === 'llm_error' ? 'The AI service did not answer for this movement. Nothing is shown rather than a guess.' : m.status === 'unverified' ? STATUS.unverified.help : 'The report text does not explain this movement, so no explanation is shown.'}</p>
          )}

          {m.status === 'indirect' && (
            <p className="mt-2 text-sm text-amber">{m.viaComponents ? 'Explained through its components below.' : 'Only a related driver is stated, not the cause of this exact line.'}</p>
          )}

          {m.viaComponents && m.components && m.components.length > 0 && (
            <div className="mt-4 overflow-hidden rounded-xl border border-line">
              <table className="w-full text-left text-sm">
                <caption className="sr-only">Components that explain {m.label}</caption>
                <thead className="bg-surface2 text-ink3"><tr><th scope="col" className="px-3 py-2 font-medium">Component</th><th scope="col" className="px-3 py-2 font-medium">Movement</th><th scope="col" className="hidden px-3 py-2 font-medium sm:table-cell">Change</th><th scope="col" className="px-3 py-2 font-medium">Status</th></tr></thead>
                <tbody>
                  {m.components.map((c) => (
                    <tr key={c.label} className="border-t border-line">
                      <th scope="row" className="px-3 py-2 font-medium">{c.label}</th>
                      <td className="num px-3 py-2 text-ink2">{money(c.prior, currency)} &rarr; {money(c.current, currency)}</td>
                      <td className="num hidden px-3 py-2 sm:table-cell">{signedPct(c.changePct)}</td>
                      <td className="px-3 py-2"><StatusChip status={c.status} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {m.quotes.length > 0 && (
          <div>
            <p className="label mb-3">From the report</p>
            {shown.length > 0 && (
              <div className="space-y-3.5" aria-label="Supporting quotes">
                {shown.map((q, i) => <QuoteBlock key={i} q={q} onView={onViewQuote} label={m.label} />)}
              </div>
            )}
            {hidden.length > 0 && (
              <div className={shown.length ? 'mt-3' : ''}>
                <button type="button" className="text-sm text-accent-ink underline underline-offset-4" aria-expanded={others} onClick={() => setOthers((v) => !v)}>{others ? 'Hide other passages' : `Show other passages (${hidden.length})`}</button>
                {others && <div className="mt-3 space-y-3.5">{hidden.map((q, i) => <QuoteBlock key={i} q={q} onView={onViewQuote} label={m.label} />)}</div>}
              </div>
            )}
          </div>
        )}
      </div>

      {m.unexplainedPart && <p className="mt-4 text-sm text-ink2"><span className="font-semibold text-ink">Not explained:</span> {m.unexplainedPart}</p>}
      {m.flags.length > 0 && (
        <ul className="mt-3 space-y-1.5">
          {m.flags.map((f) => <li key={f} className="flex items-start gap-2 rounded-lg border border-amber/40 bg-amber/10 px-3 py-2 text-[13px] text-ink"><TriangleAlert size={14} className="mt-0.5 shrink-0 text-amber" aria-hidden /> {f}</li>)}
        </ul>
      )}
      {m.modelNote && <p className="mt-3 rounded-lg border border-line bg-surface2 px-3 py-2 text-[13px] italic text-ink2">{m.modelNote}</p>}
    </article>
  );
}

function RagSkeleton({ pending }: { pending: boolean }) {
  return (
    <div role="status" aria-live="polite" className="space-y-4">
      <p className="flex items-center gap-2.5 text-ink2"><Loader2 size={18} className="animate-spin" aria-hidden /> {pending ? 'Waiting to start: the explanations follow the numbers.' : 'Writing and verifying explanations...'}</p>
      {[0, 1, 2].map((i) => (
        <div key={i} className="card card-pad">
          <div className="skeleton h-6 w-2/5" />
          <div className="skeleton mt-3 h-4 w-3/5" />
          <div className="skeleton mt-5 h-4 w-full" />
          <div className="skeleton mt-2 h-4 w-[92%]" />
          <div className="skeleton mt-5 h-16 w-full" />
        </div>
      ))}
    </div>
  );
}

interface Props {
  rag: Rag;
  currency: string;
  onViewQuote: (q: Quote, label: string) => void;
  onRetry: () => void;
}

export function RagSection({ rag, currency, onViewQuote, onRetry }: Props) {
  const labelFor = (metric: string) => rag.movements.find((m) => m.metric === metric)?.label ?? metric;
  return (
    <section aria-labelledby="rag-h" className="min-h-[28rem]">
      <h2 id="rag-h" className="font-display text-2xl font-semibold sm:text-3xl">Why did these numbers move?</h2>

      {(rag.status === 'running' || rag.status === 'pending') && <div className="mt-5"><RagSkeleton pending={rag.status === 'pending'} /></div>}

      {rag.status === 'unavailable' && (
        <div className="card card-pad mt-5">
          <p className="flex items-start gap-2.5 text-ink"><TriangleAlert size={20} className="mt-0.5 shrink-0 text-amber" aria-hidden /> Explanations unavailable right now. Everything above is still valid.</p>
          <button type="button" className="btn-ghost mt-4" onClick={onRetry}><RefreshCw size={16} aria-hidden /> Retry</button>
        </div>
      )}

      {rag.status === 'ready' && (
        <>
          <p className="num mt-2 text-lg"><span className="font-semibold">{rag.explained} of {rag.total} movements explained</span></p>
          <p className="prose-body mt-1 text-sm">Only explanations whose quotes were found word-for-word in the report count as explained.</p>

          {rag.movements.length === 0 ? (
            <p className="card card-pad mt-5 text-ink2">No line moved enough between the two years to need an explanation.</p>
          ) : (
            <div className="mt-5 space-y-4">
              {rag.movements.map((m) => <MovementCard key={m.metric} m={m} currency={currency} onViewQuote={onViewQuote} />)}
            </div>
          )}

          {rag.suggestions.length > 0 && (
            <aside aria-labelledby="sug-h" className="mt-6 rounded-2xl border-2 border-dashed border-line-strong p-4 sm:p-6">
              <h3 id="sug-h" className="font-display text-lg font-semibold text-ink2">AI suggestions (not verified)</h3>
              <p className="mt-1 text-sm text-ink3">Suggestions are never counted as explained. They come from the reported numbers only and are not evidence.</p>
              <ul className="mt-4 space-y-3">
                {rag.suggestions.map((s, i) => (
                  <li key={i} className="text-[15px] text-ink2"><span className="font-semibold text-ink">{labelFor(s.metric)}:</span> {s.text}</li>
                ))}
              </ul>
            </aside>
          )}

          {rag.notes.length > 0 && (
            <ul className="mt-5 space-y-1 text-[13px] text-ink3">
              {rag.notes.map((n) => <li key={n}>{n}</li>)}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
