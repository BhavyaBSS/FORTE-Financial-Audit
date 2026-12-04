import { ArrowDownRight, ArrowUpRight, Equal, Minus, Sparkles, Target, TriangleAlert, UserPen, Users, CircleDashed } from 'lucide-react';
import { changeText, exact, fy, money, NA } from '../lib/format';
import { ORIGIN } from '../lib/status';
import type { Line, Origin } from '../types/report';

const ORIGIN_ICON: Record<Origin, typeof Users> = { parser_vote: Users, identity: Equal, single_candidate: Target, model_read: Sparkles, auditor_entry: UserPen };

function Tile({ line, currency, year, priorYear, onOpen }: { line: Line; currency: string; year: number; priorYear: number; onOpen: (l: Line) => void }) {
  const OIcon = ORIGIN_ICON[line.origin];
  const text = changeText(line.current, line.prior, line.changePct);
  const flip = line.current != null && line.prior != null && line.current * line.prior < 0;
  const up = (line.changePct ?? 0) > 0;
  const Trend = line.changePct == null || flip ? Minus : up ? ArrowUpRight : ArrowDownRight;
  const flagged = line.status !== 'ok';
  return (
    <button
      type="button"
      onClick={() => onOpen(line)}
      className={`group flex h-full w-full flex-col rounded-xl border bg-surface p-4 text-left transition-colors hover:bg-surface2 ${line.status === 'check' ? 'border-amber/70' : line.status === 'missing' ? 'border-dashed border-line-strong' : 'border-line hover:border-line-strong'}`}
      aria-label={`${line.label}: ${money(line.current, currency)} in ${year}. Open its source.`}
    >
      <span className="flex items-start justify-between gap-2">
        <span className="text-[15px] font-medium leading-snug">{line.label}</span>
        <span className="mt-0.5 shrink-0 text-ink3" title={ORIGIN[line.origin].short}><OIcon size={15} aria-hidden /><span className="sr-only">Origin: {ORIGIN[line.origin].short}</span></span>
      </span>
      <span className="num mt-2 font-display text-[1.65rem] font-semibold leading-none" title={line.current == null ? 'Not found in the statements' : exact(line.current, currency)}>
        {line.current == null ? NA : money(line.current, currency)}
      </span>
      <span className="num mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-ink2">
        <span title={line.prior == null ? 'Not found in the statements' : exact(line.prior, currency)}>{fy(priorYear)} {line.prior == null ? NA : money(line.prior, currency)}</span>
        <span className="inline-flex items-center gap-0.5 text-ink"><Trend size={14} aria-hidden />{text}</span>
      </span>
      {flagged && (
        <span className={`mt-3 inline-flex w-fit items-center gap-1.5 rounded-full border px-2 py-0.5 text-[12px] font-semibold ${line.status === 'check' ? 'border-amber/60 bg-amber/10 text-amber' : 'border-dashed border-ink3 text-ink2'}`}>
          {line.status === 'check' ? <TriangleAlert size={13} aria-hidden /> : <CircleDashed size={13} aria-hidden />}
          {line.status === 'check' ? 'Check' : 'Missing'}
        </span>
      )}
      {line.status === 'check' && <span className="mt-2 text-[13px] text-ink2">Readers disagreed; please confirm this value.</span>}
    </button>
  );
}

export function StatementGroup({ title, lines, currency, year, priorYear, onOpen }: { title: string; lines: Line[]; currency: string; year: number; priorYear: number; onOpen: (l: Line) => void }) {
  // lines that need a look come first; otherwise statement order is kept
  const sorted = [...lines].sort((a, b) => Number(b.status !== 'ok') - Number(a.status !== 'ok'));
  return (
    <div>
      <h3 className="font-display text-lg font-semibold">{title}</h3>
      {sorted.length === 0 ? (
        <p className="mt-2 text-sm text-ink3">No lines were extracted for this statement.</p>
      ) : (
        <ul className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {sorted.map((l) => <li key={l.key}><Tile line={l} currency={currency} year={year} priorYear={priorYear} onOpen={onOpen} /></li>)}
        </ul>
      )}
    </div>
  );
}

/** One visible line explaining the little origin icons: nothing is hidden in a tooltip. */
export function OriginLegend({ lines }: { lines: Line[] }) {
  const present = [...new Set(lines.map((l) => l.origin))];
  if (!present.length) return null;
  return (
    <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[13px] text-ink3">
      <span>Icon in each corner shows how a number was obtained:</span>
      {present.map((o) => {
        const I = ORIGIN_ICON[o];
        return <span key={o} className="inline-flex items-center gap-1.5"><I size={13} aria-hidden /> {ORIGIN[o].short}</span>;
      })}
    </p>
  );
}
