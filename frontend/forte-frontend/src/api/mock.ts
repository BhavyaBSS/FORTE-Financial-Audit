import type { Api, AppConfig, Benchmark, DemoSummary, Forecast, JobStatus, ManualResult, RagStatus, Report } from '../types/report';

/**
 * Mock API: reads /public/demo/*.json. Uploaded files are NOT read; a mock job plays a timed fake run (about 6 s)
 * and then shows the Datadog sample, clearly labelled as such.
 */
const asset = (p: string) => `${import.meta.env.BASE_URL}${p}`.replace(/^\/\//, '/');
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const cache = new Map<string, Promise<unknown>>();
function getJson<T>(path: string): Promise<T> {
  if (!cache.has(path)) {
    cache.set(
      path,
      fetch(asset(path)).then((r) => {
        if (!r.ok) throw new Error(`Could not load ${path} (${r.status})`);
        return r.json();
      }),
    );
  }
  return cache.get(path) as Promise<T>;
}

// ------------------------------------------------------------------ timed fake run
const STAGES = [
  { stage: 'finding_pages', message: 'Finding the financial statements' },
  { stage: 'reading_tables', message: 'Reading the tables (7 readers voting)' },
  { stage: 'validating_scoring', message: 'Checking the numbers and scoring' },
  { stage: 'reading_commentary', message: 'Reading the commentary and verifying quotes' },
] as const;
/** cumulative ms at which each stage ends; extraction is ready when stage 3 ends, the run ends with stage 4 */
const ENDS = [1300, 2600, 3900, 6200];

interface MockJob { start: number; fileName: string }
const key = (id: string) => `forte-mock-job:${id}`;

function readJob(id: string): MockJob | null {
  try {
    const raw = localStorage.getItem(key(id));
    return raw ? (JSON.parse(raw) as MockJob) : null;
  } catch {
    return null;
  }
}

function jobStatus(jobId: string): JobStatus {
  const job = readJob(jobId);
  if (!job) {
    // Demo reports (and anything not started in this browser) are already finished.
    return { jobId, state: 'ready', stage: 'done', stageIndex: 4, message: 'Done', elapsedSeconds: 0, extractionReady: true, ragStatus: 'ready' };
  }
  const t = Date.now() - job.start;
  const idx = ENDS.findIndex((end) => t < end);
  const extractionReady = t >= ENDS[2];
  const done = idx === -1;
  const ragStatus: RagStatus = done ? 'ready' : extractionReady ? 'running' : 'pending';
  const i = done ? 3 : idx;
  return {
    jobId,
    state: done ? 'ready' : 'running',
    stage: done ? 'done' : STAGES[i].stage,
    stageIndex: i + 1,
    message: done ? 'Done' : STAGES[i].message,
    elapsedSeconds: Math.min(t, ENDS[3]) / 1000,
    extractionReady,
    ragStatus,
  };
}

export const mockApi: Api = {
  async getConfig(): Promise<AppConfig> {
    return { maxUploadMb: 60, accessCodeRequired: false };
  },

  async listDemos(): Promise<DemoSummary[]> {
    const all = await getJson<DemoSummary[]>('demo/index.json');
    return all.filter((d) => !d.hidden);
  },

  async createJob(file: File): Promise<{ jobId: string }> {
    await sleep(500);
    const jobId = `mock-${Date.now().toString(36)}`;
    try {
      localStorage.setItem(key(jobId), JSON.stringify({ start: Date.now(), fileName: file.name } satisfies MockJob));
    } catch {
      /* private mode: the run just finishes instantly */
    }
    return { jobId };
  },

  async getJob(jobId: string): Promise<JobStatus> {
    return jobStatus(jobId);
  },

  async getReport(jobId: string): Promise<Report> {
    const demos = await getJson<DemoSummary[]>('demo/index.json');
    const demo = demos.find((d) => d.id === jobId);
    if (demo?.file) return structuredClone(await getJson<Report>(`demo/${demo.file}`));

    const job = readJob(jobId);
    if (!job) throw new Error('This report was not found. Mock mode only knows the demo reports and runs started in this browser.');
    const base = structuredClone(await getJson<Report>('demo/datadog.json'));
    const status = jobStatus(jobId);
    base.jobId = jobId;
    base.sample = true;
    base.sourceFile = job.fileName;
    base.sampleNote = `Mock mode: "${job.fileName}" was not read. This is the Datadog FY2025 sample. Connect the FORTE API (VITE_USE_MOCK=false) to analyse real files.`;
    if (status.ragStatus !== 'ready') {
      base.rag = { status: status.ragStatus, explained: 0, total: 0, movements: [], suggestions: [], notes: [] };
    }
    return base;
  },

  async setManualValue(): Promise<ManualResult> {
    await sleep(700);
    // Fixed response (mock mode): the number typed is NOT used to recompute anything.
    const r = await getJson<Report>('demo/datadog.json');
    return { checks: r.checks, zscore: r.zscore, missingFields: [] };
  },

  async getBenchmark(jobId, opts): Promise<Benchmark> {
    const r = await mockApi.getReport(jobId);
    const b = r.benchmark;
    if (!b) {
      return { sector: r.company.sector, tier: r.company.tier, basis: '', peerCount: 0, peerNames: [], adjacentPeers: [], sectorPeers: 0, availableSectors: [], warnings: [], caveat: null, metrics: [], message: 'No benchmark is available for this report.' };
    }
    const sector = opts?.sector ?? b.sector;
    const tier = opts?.tier ?? b.tier;
    if (sector === b.sector && tier === b.tier) return b;
    await sleep(350);
    return {
      ...b, sector, tier, basis: '', peerCount: 0, peerNames: [], adjacentPeers: [], sectorPeers: 0, metrics: [], caveat: null,
      message: 'Mock mode only holds the comparison computed for the sample’s own sector and tier. Connect the FORTE API to compare against other peer groups.',
    };
  },

  async getForecast(jobId): Promise<Forecast> {
    const r = await mockApi.getReport(jobId);
    return r.forecast ?? { forYear: 0, currency: r.company.currency, withheldReason: 'No forecast is available for this report.', rows: [], scorecard: [], trainedOn: 0, methodNote: '' };
  },

  async retryRag(): Promise<void> {
    await sleep(600);
  },

  pageImageUrl(_jobId: string, page: number): string {
    return asset(`demo/pages/datadog/p${page}.png`);
  },
};
