/**
 * The contract between the FORTE API and this app.
 * `public/demo/datadog.json` is the reference instance (real pipeline output on Datadog's FY2025 10-K).
 * Items marked ADDED are small extensions to the original spec; the backend adapter must produce them.
 */
export type Zone = 'safe' | 'grey' | 'distress';
/** Zone as shown in the UI: `unknown` = Z'' could not be computed. */
export type ZoneKey = Zone | 'unknown';

export type Origin = 'parser_vote' | 'identity' | 'single_candidate' | 'model_read' | 'auditor_entry';
// parser_vote: at least two table readers agreed
// identity: derived from an accounting identity (e.g. assets = liabilities + equity)
// single_candidate: only one possible row on the statement pages
// model_read: an AI read the page; accepted only because label and numbers appeared verbatim and passed the identity checks
// auditor_entry: typed in by the user

export type Units = 'units' | 'thousands' | 'millions' | 'billions';

export interface Line {
  key: string;
  label: string;
  current: number | null;
  prior: number | null;
  older?: number | null; // full currency units
  changePct: number | null;
  page: number | null;
  sourceLabel: string | null;
  status: 'ok' | 'check' | 'missing'; // 'check' = readers disagreed
  origin: Origin;
}

export interface Company {
  name: string;
  sector: string;
  industry: string | null;
  sectorConfidence: number;
  needsSectorConfirmation: boolean;
  tier: 'Low' | 'Mid' | 'High';
  tierBasis: string;
  revenueUsd: number | null;
  currency: string;
  unit: 'units' | 'thousands' | 'millions' | 'billions' | 'crores' | 'lakhs';
  basis: 'consolidated' | 'standalone';
  fiscalYear: number;
  priorYear: number;
  notes: string[];
}

export interface MissingField {
  field: string;
  label: string;
  whyNeeded: string;
}

export interface CheckItem {
  year: number | null;
  name: string;
  passed: boolean;
  detail: string;
}

export interface ZComponent {
  key: 'x1' | 'x2' | 'x3' | 'x4';
  label: string;
  value: number;
  weight: number;
  contribution: number;
}

export interface ZScore {
  value: number | null;
  zone: Zone | null;
  priorValue: number | null;
  priorZone: Zone | null;
  components: ZComponent[];
  approximations: string[];
  withheldReason: string | null;
  notApplicableReason: string | null;
}

export type RagStatus = 'pending' | 'running' | 'ready' | 'unavailable';
export type MovementStatus = 'verified' | 'partial' | 'indirect' | 'unverified' | 'insufficient_evidence' | 'llm_error';

export interface Quote {
  text: string;
  page: number;
  section: string;
  role: 'cause' | 'context' | 'unrelated';
  verification: 'verified' | 'verified-auto-cited';
}

/** ADDED (optional): the components that explain a total when `viaComponents` is true. Comes from forte.explain_components. */
export interface MovementComponent {
  label: string;
  prior: number | null;
  current: number | null;
  changePct: number | null;
  status: MovementStatus;
}

export interface Movement {
  metric: string;
  label: string;
  fromYear: number;
  toYear: number;
  prior: number;
  current: number;
  delta: number;
  changePct: number | null;
  swing: string | null; // e.g. 'profit to loss'
  status: MovementStatus;
  explanation: string | null;
  quotes: Quote[];
  unexplainedPart: string | null;
  viaComponents: boolean;
  components?: MovementComponent[];
  flags: string[];
  modelNote?: string;
}

export interface Suggestion {
  metric: string;
  text: string;
}

export interface Rag {
  status: RagStatus;
  explained: number;
  total: number;
  movements: Movement[];
  suggestions: Suggestion[];
  notes: string[];
}

export interface BenchmarkMetric {
  key: string;
  label: string;
  kind: 'pct' | 'x';
  company: number | null;
  peerMedian: number | null;
  peerMin: number | null;
  peerMax: number | null;
  n: number;
  position: 'above' | 'within' | 'below' | null;
  rank: string | null;
  reliability: 'indicative' | 'reasonable';
  approx: boolean;
}

export interface Benchmark {
  sector: string;
  tier: 'Low' | 'Mid' | 'High';
  basis: string;
  peerCount: number;
  peerNames: string[];
  adjacentPeers: string[];
  sectorPeers: number;
  availableSectors: string[];
  warnings: string[];
  caveat: string | null;
  message: string | null;
  metrics: BenchmarkMetric[];
}

export interface ForecastRow {
  key: string;
  label: string;
  lastActual: number;
  forecast: number;
  changePct: number;
  low: number | null;
  high: number | null; // null when derived
  skillVsLastYear: number | null; // 0.06 = beats naive by 6%
  derived: boolean;
  note?: string;
  history: { year: number; value: number }[];
}

export interface ForecastScore {
  key: string;
  label: string;
  n: number;
  beatsNaive: number;
  directionRight: number;
  rangeHolds: number;
}

export interface Forecast {
  forYear: number;
  currency: string;
  withheldReason: string | null;
  rows: ForecastRow[];
  scorecard: ForecastScore[];
  trainedOn: number;
  methodNote: string;
}

export interface Report {
  jobId: string;
  sample?: boolean;
  sampleNote?: string;
  sourceFile: string;
  pagesAvailable: number[]; // pages with a PNG in mock mode
  company: Company;
  warnings: string[];
  statements: { balanceSheet: Line[]; income: Line[] };
  missingFields: MissingField[];
  checks: { passed: number; total: number; items: CheckItem[] };
  zscore: ZScore;
  rag: Rag;
  benchmark: Benchmark | null;
  forecast: Forecast | null;
}

// ---------------------------------------------------------------- jobs and API

export interface JobStatus {
  jobId: string;
  state: 'queued' | 'running' | 'needs_input' | 'ready' | 'error';
  stage: 'finding_pages' | 'reading_tables' | 'validating_scoring' | 'reading_commentary' | 'done' | 'error';
  stageIndex: number; // 1..4
  message: string;
  elapsedSeconds: number;
  extractionReady: boolean;
  ragStatus: RagStatus;
  queuePosition?: number; // jobs run one at a time
  error?: string;
}

export interface DemoSummary {
  id: string;
  company: string;
  sector: string;
  zone: Zone | null;
  zScore: number | null;
  sample: boolean;
  /** mock mode only: file name under public/demo */
  file?: string;
  /** mock mode only: dev fixtures that exercise one state; not listed on the Upload page */
  hidden?: boolean;
  note?: string;
}

/** ADDED: GET /api/config lets the backend say what upload rules apply. */
export interface AppConfig {
  maxUploadMb: number;
  accessCodeRequired: boolean;
}

export interface ManualBody {
  field: string;
  year: 'current' | 'prior';
  value: number;
  units: Units;
}

export type ManualResult = Pick<Report, 'checks' | 'zscore' | 'missingFields'>;

export interface Api {
  getConfig(): Promise<AppConfig>;
  listDemos(): Promise<DemoSummary[]>;
  createJob(file: File, accessCode?: string): Promise<{ jobId: string }>;
  getJob(jobId: string): Promise<JobStatus>; // poll this
  getReport(jobId: string): Promise<Report>;
  setManualValue(jobId: string, body: ManualBody): Promise<ManualResult>;
  getBenchmark(jobId: string, opts?: { sector?: string; tier?: 'Low' | 'Mid' | 'High' }): Promise<Benchmark>;
  getForecast(jobId: string): Promise<Forecast>;
  retryRag(jobId: string): Promise<void>;
  pageImageUrl(jobId: string, page: number): string;
}
