import type { Api, AppConfig, Benchmark, DemoSummary, Forecast, JobStatus, ManualBody, ManualResult, Report } from '../types/report';

/** Real client. Relative URLs, same origin by default (FastAPI serving dist/). Set VITE_API_BASE to point elsewhere. */
const BASE = (import.meta.env.VITE_API_BASE ?? '').replace(/\/$/, '');

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function http<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, init);
  } catch {
    throw new ApiError(0, 'Could not reach the FORTE server. Check your connection and try again.');
  }
  if (!res.ok) {
    let detail = '';
    try {
      const body = await res.json();
      detail = typeof body?.detail === 'string' ? body.detail : typeof body?.error === 'string' ? body.error : '';
    } catch {
      /* not JSON */
    }
    const fallback: Record<number, string> = {
      401: 'An access code is required, or the one you entered is wrong.',
      404: 'That report was not found. It may have expired.',
      413: 'That file is too large for this server.',
      429: 'The server is busy. Try again in a moment.',
    };
    throw new ApiError(res.status, detail || fallback[res.status] || `The server answered with an error (${res.status}).`);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

const json = (body: unknown): RequestInit => ({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

export const realApi: Api = {
  async getConfig(): Promise<AppConfig> {
    try {
      return await http<AppConfig>('/api/config');
    } catch {
      return { maxUploadMb: 60, accessCodeRequired: false };
    }
  },
  listDemos: () => http<DemoSummary[]>('/api/demos'),
  createJob(file, accessCode) {
    const form = new FormData();
    form.append('file', file);
    if (accessCode) form.append('access_code', accessCode);
    return http<{ jobId: string }>('/api/jobs', { method: 'POST', body: form });
  },
  getJob: (id) => http<JobStatus>(`/api/jobs/${encodeURIComponent(id)}`),
  getReport: (id) => http<Report>(`/api/jobs/${encodeURIComponent(id)}/report`),
  setManualValue: (id, body: ManualBody) => http<ManualResult>(`/api/jobs/${encodeURIComponent(id)}/manual`, json(body)),
  getBenchmark(id, opts) {
    const q = new URLSearchParams();
    if (opts?.sector) q.set('sector', opts.sector);
    if (opts?.tier) q.set('tier', opts.tier);
    const qs = q.toString();
    return http<Benchmark>(`/api/jobs/${encodeURIComponent(id)}/benchmark${qs ? `?${qs}` : ''}`);
  },
  getForecast: (id) => http<Forecast>(`/api/jobs/${encodeURIComponent(id)}/forecast`),
  async retryRag(id) {
    await http<void>(`/api/jobs/${encodeURIComponent(id)}/rag/retry`, { method: 'POST' });
  },
  pageImageUrl: (id, page) => `${BASE}/api/jobs/${encodeURIComponent(id)}/page/${page}.png`,
};
