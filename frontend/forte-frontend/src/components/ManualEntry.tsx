import { useId, useState, type FormEvent } from 'react';
import { CheckCircle2, Loader2, TriangleAlert } from 'lucide-react';
import { USE_MOCK } from '../api';
import { fy } from '../lib/format';
import { useJob } from '../store/useJob';
import type { Units } from '../types/report';

/** "1,234.5", "(1,234)", "-12", "−12" -> number | null */
export function parseTyped(raw: string): number | null {
  let t = raw.trim().replace(/[,\s$€£₹]/g, '').replace(/−/g, '-');
  if (!t) return null;
  const paren = /^\(.*\)$/.test(t);
  if (paren) t = t.slice(1, -1);
  if (!/^-?\d*\.?\d+$/.test(t)) return null;
  const n = Number(t);
  return Number.isFinite(n) ? (paren ? -Math.abs(n) : n) : null;
}

interface Props {
  field: string;
  label: string;
  year: number;
  priorYear: number;
  /** preselect which year the value is for */
  defaultYear?: 'current' | 'prior';
  onDone?: () => void;
}

/** One manual entry: value, year, units. Submits through the store, which updates the line, the checks and the Z'' from the API answer. */
export function ManualEntry({ field, label, year, priorYear, defaultYear = 'current', onDone }: Props) {
  const submitManual = useJob((s) => s.submitManual);
  const id = useId();
  const [raw, setRaw] = useState('');
  const [which, setWhich] = useState<'current' | 'prior'>(defaultYear);
  const [units, setUnits] = useState<Units>('units');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    const value = parseTyped(raw);
    if (value == null) {
      setErr('Type the number as printed in the report, for example 137,789 or (44,373).');
      return;
    }
    setErr(null);
    setBusy(true);
    try {
      await submitManual({ field, year: which, value, units });
      setSaved(true);
      onDone?.();
    } catch (e2) {
      setErr(e2 instanceof Error ? e2.message : 'The value could not be saved. Try again.');
    } finally {
      setBusy(false);
    }
  }

  const input = 'min-h-[44px] rounded-xl border border-line-strong bg-bg px-3 text-ink placeholder:text-ink3';
  return (
    <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-end" noValidate>
      <div>
        <label htmlFor={`${id}-v`} className="block text-sm font-semibold">Value for {label}</label>
        <input id={`${id}-v`} inputMode="decimal" autoComplete="off" value={raw} onChange={(e) => { setRaw(e.target.value); setSaved(false); }} placeholder="e.g. 137,789" className={`${input} num mt-1.5 w-full`} aria-describedby={err ? `${id}-e` : undefined} aria-invalid={!!err} />
      </div>
      <div>
        <label htmlFor={`${id}-y`} className="block text-sm font-semibold">Year</label>
        <select id={`${id}-y`} value={which} onChange={(e) => setWhich(e.target.value as 'current' | 'prior')} className={`${input} mt-1.5 w-full`}>
          <option value="current">{fy(year)} (current)</option>
          <option value="prior">{fy(priorYear)} (prior)</option>
        </select>
      </div>
      <div>
        <label htmlFor={`${id}-u`} className="block text-sm font-semibold">Units</label>
        <select id={`${id}-u`} value={units} onChange={(e) => setUnits(e.target.value as Units)} className={`${input} mt-1.5 w-full`}>
          <option value="units">units</option>
          <option value="thousands">thousands</option>
          <option value="millions">millions</option>
          <option value="billions">billions</option>
        </select>
      </div>
      <button type="submit" className="btn-primary" disabled={busy || !raw.trim()} style={busy || !raw.trim() ? { opacity: 0.5 } : undefined}>
        {busy ? <Loader2 size={18} className="animate-spin" aria-hidden /> : null} Save value
      </button>
      <div className="sm:col-span-full" aria-live="polite">
        {err && <p id={`${id}-e`} className="flex items-start gap-2 text-sm text-rose" role="alert"><TriangleAlert size={16} className="mt-0.5 shrink-0" aria-hidden /> {err}</p>}
        {saved && !err && (
          <p className="flex items-start gap-2 text-sm text-mint"><CheckCircle2 size={16} className="mt-0.5 shrink-0" aria-hidden /> Saved and tagged as an auditor entry.{USE_MOCK ? ' Demo mode: the checks and score come from a fixed answer, not from this number.' : ''}</p>
        )}
      </div>
    </form>
  );
}
