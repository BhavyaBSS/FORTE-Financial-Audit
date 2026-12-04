import { useMemo, useState } from 'react';
import { CheckCircle2, ChevronDown, TriangleAlert, XCircle } from 'lucide-react';
import { fy } from '../lib/format';
import type { Report } from '../types/report';

export function ChecksStrip({ checks, note }: { checks: Report['checks']; note?: string | null }) {
  const failed = checks.items.filter((c) => !c.passed);
  const allOk = checks.total > 0 && failed.length === 0 && checks.passed === checks.total;
  const [open, setOpen] = useState(failed.length > 0); // failed checks open by default

  const groups = useMemo(() => {
    const m = new Map<number | null, Report['checks']['items']>();
    for (const c of checks.items) m.set(c.year, [...(m.get(c.year) ?? []), c]);
    // newest year first, cross-statement checks (year null) last; failed first inside each group
    return [...m.entries()]
      .sort(([a], [b]) => (a === null ? 1 : b === null ? -1 : b - a))
      .map(([year, items]) => [year, [...items].sort((x, y) => Number(x.passed) - Number(y.passed))] as const);
  }, [checks.items]);

  return (
    <section aria-labelledby="checks-h" className="card">
      <button type="button" className="flex w-full items-center justify-between gap-3 p-4 text-left sm:p-5" aria-expanded={open} aria-controls="checks-list" onClick={() => setOpen((v) => !v)}>
        <span className="flex min-w-0 items-center gap-3">
          {allOk ? <CheckCircle2 size={26} className="shrink-0 text-mint" aria-hidden /> : <TriangleAlert size={26} className="shrink-0 text-amber" aria-hidden />}
          <span>
            <span id="checks-h" className="num block font-display text-xl font-semibold">
              {allOk ? `${checks.passed} / ${checks.total} checks passed` : `${checks.passed} / ${checks.total} passed, ${failed.length} need${failed.length === 1 ? 's' : ''} review`}
            </span>
            <span className="block text-sm text-ink3">{allOk ? 'Accounting identities and sanity checks on every year read.' : 'Failed checks are listed first.'}</span>
          </span>
        </span>
        <ChevronDown size={20} className={`shrink-0 text-ink2 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden />
      </button>
      {note && <p className="border-t border-line px-4 py-2.5 text-sm text-ink2 sm:px-5">{note}</p>}
      {open && (
        <div id="checks-list" className="space-y-5 border-t border-line p-4 sm:p-5">
          {checks.items.length === 0 && <p className="text-sm text-ink3">No checks were reported for this report.</p>}
          {groups.map(([year, items]) => (
            <div key={String(year)}>
              <h3 className="label mb-2">{year == null ? 'Across both statements' : fy(year)}</h3>
              <ul className="space-y-2">
                {items.map((c, i) => (
                  <li key={`${c.name}-${i}`} className="flex items-start gap-2.5 text-[15px]">
                    {c.passed ? <CheckCircle2 size={18} className="mt-0.5 shrink-0 text-mint" aria-label="Passed" /> : <XCircle size={18} className="mt-0.5 shrink-0 text-rose" aria-label="Failed" />}
                    <span className="min-w-0">
                      <span className={c.passed ? 'text-ink' : 'font-semibold text-ink'}>{c.name}</span>
                      <span className="num block text-[13px] text-ink3">{c.detail}</span>
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
