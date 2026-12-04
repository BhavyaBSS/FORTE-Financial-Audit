import { create } from 'zustand';
import { api } from '../api';
import { UNIT_FACTOR } from '../lib/format';
import type { Line, ManualBody, Rag, Report, ZoneKey } from '../types/report';

/** idle -> uploading -> analyzing -> (needs_input) -> ready, with error reachable from any state. The job id lives in the URL. */
export type Phase = 'idle' | 'uploading' | 'analyzing' | 'needs_input' | 'ready' | 'error';

const INCOME_KEYS = new Set(['revenue', 'cogs', 'gross_profit', 'research_development', 'sales_marketing', 'general_admin', 'sga', 'operating_income', 'interest_expense', 'pretax_income', 'net_income']);

interface JobState {
  phase: Phase;
  error: string | null;
  report: Report | null;
  loading: boolean;
  /** which keys were typed in by the user in this session (shown with an "auditor entry" tag) */
  lastManualNote: string | null;
  setPhase: (p: Phase, error?: string | null) => void;
  loadReport: (jobId: string) => Promise<void>;
  setRag: (rag: Rag) => void;
  retryRag: () => Promise<void>;
  submitManual: (body: ManualBody) => Promise<void>;
  reset: () => void;
}

export const useJob = create<JobState>((set, get) => ({
  phase: 'idle',
  error: null,
  report: null,
  loading: false,
  lastManualNote: null,

  setPhase: (phase, error = null) => set({ phase, error }),

  async loadReport(jobId) {
    set({ loading: true, error: null, report: get().report?.jobId === jobId ? get().report : null });
    try {
      const report = await api.getReport(jobId);
      set({ report, loading: false, phase: report.missingFields.length ? 'needs_input' : 'ready', lastManualNote: null });
    } catch (e) {
      set({ loading: false, report: null, phase: 'error', error: e instanceof Error ? e.message : 'The report could not be loaded.' });
    }
  },

  setRag(rag) {
    const r = get().report;
    if (r) set({ report: { ...r, rag } });
  },

  async retryRag() {
    const r = get().report;
    if (!r) return;
    set({ report: { ...r, rag: { ...r.rag, status: 'running' } } });
    try {
      await api.retryRag(r.jobId);
    } catch {
      const cur = get().report;
      if (cur) set({ report: { ...cur, rag: { ...cur.rag, status: 'unavailable' } } });
    }
  },

  async submitManual(body) {
    const r = get().report;
    if (!r) return;
    const res = await api.setManualValue(r.jobId, body);
    const factor = UNIT_FACTOR[body.units];
    const value = body.value * factor;
    const groups = ['balanceSheet', 'income'] as const;
    const statements = { balanceSheet: [...r.statements.balanceSheet], income: [...r.statements.income] };
    let found = false;
    for (const g of groups) {
      statements[g] = statements[g].map((l) => {
        if (l.key !== body.field) return l;
        found = true;
        return applyEntry(l, body.year, value);
      });
    }
    if (!found) {
      const missing = r.missingFields.find((m) => m.field === body.field);
      const g = INCOME_KEYS.has(body.field) ? 'income' : 'balanceSheet';
      const base: Line = { key: body.field, label: missing?.label ?? body.field, current: null, prior: null, changePct: null, page: null, sourceLabel: null, status: 'missing', origin: 'auditor_entry' };
      statements[g] = [...statements[g], applyEntry(base, body.year, value)];
    }
    set({
      report: { ...r, statements, checks: res.checks, zscore: res.zscore, missingFields: res.missingFields },
      phase: res.missingFields.length ? 'needs_input' : 'ready',
      lastManualNote: 'Checks updated for the numbers above. This is not a full re-run of the report.',
    });
  },

  reset: () => set({ phase: 'idle', error: null, report: null, loading: false, lastManualNote: null }),
}));

function applyEntry(l: Line, year: 'current' | 'prior', value: number): Line {
  const next: Line = { ...l, [year]: value, status: 'ok', origin: 'auditor_entry' };
  next.changePct = next.current != null && next.prior != null && next.prior !== 0 ? (next.current - next.prior) / Math.abs(next.prior) : next.changePct;
  return next;
}

/** UI-wide: which zone colours the header and page. `forced` is the dev-only ?zone= override. */
interface UiState {
  zone: ZoneKey | null;
  forced: ZoneKey | null;
  setZone: (zone: ZoneKey | null, forced?: ZoneKey | null) => void;
}
export const useUi = create<UiState>((set) => ({
  zone: null,
  forced: null,
  setZone: (zone, forced = null) => set({ zone, forced }),
}));
