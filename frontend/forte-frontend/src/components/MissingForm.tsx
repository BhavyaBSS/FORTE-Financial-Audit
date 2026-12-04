import { CircleDashed } from 'lucide-react';
import { ManualEntry } from './ManualEntry';
import type { MissingField } from '../types/report';

export function MissingForm({ fields, year, priorYear }: { fields: MissingField[]; year: number; priorYear: number }) {
  if (!fields.length) return null;
  return (
    <section id="missing" aria-labelledby="missing-h" className="rounded-2xl border border-dashed border-amber/60 bg-amber/5 p-4 sm:p-6">
      <h2 id="missing-h" className="flex items-center gap-2 font-display text-xl font-semibold">
        <CircleDashed size={22} className="text-amber" aria-hidden /> {fields.length === 1 ? 'One line is missing' : `${fields.length} lines are missing`}
      </h2>
      <p className="prose-body mt-1.5">FORTE did not find these in the statements and will not guess them. Type each number as printed in the report. It will be tagged as an auditor entry.</p>
      <ul className="mt-5 space-y-6">
        {fields.map((f) => (
          <li key={f.field} className="rounded-xl border border-line bg-surface p-4">
            <p className="font-semibold">{f.label}</p>
            <p className="mb-4 mt-0.5 text-sm text-ink2">Why it is needed: {f.whyNeeded}</p>
            <ManualEntry field={f.field} label={f.label} year={year} priorYear={priorYear} />
          </li>
        ))}
      </ul>
    </section>
  );
}
