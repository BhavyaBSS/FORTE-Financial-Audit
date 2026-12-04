import { useEffect, useRef, useState, type DragEvent } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { FileUp, FlaskConical, Loader2, TriangleAlert, X } from 'lucide-react';
import { api, USE_MOCK } from '../api';
import { ZoneChip } from '../components/ZoneIcon';
import { fileSize, num } from '../lib/format';
import { useTitle } from '../lib/hooks';
import { zoneKey } from '../lib/zone';
import { useJob } from '../store/useJob';
import type { AppConfig, DemoSummary } from '../types/report';

async function checkPdf(file: File, maxMb: number): Promise<string | null> {
  if (!/\.pdf$/i.test(file.name) && file.type !== 'application/pdf') return "That file isn't a PDF. FORTE reads annual-report PDFs only.";
  if (file.size === 0) return 'That file is empty. Choose the PDF again.';
  if (file.size > maxMb * 1024 * 1024) return `That file is ${fileSize(file.size)}. The limit is ${maxMb} MB.`;
  try {
    const head = await file.slice(0, 5).text();
    if (head !== '%PDF-') return "That file has a .pdf name but doesn't look like a PDF. Export it again from the original.";
  } catch {
    /* unreadable header: let the server decide */
  }
  return null;
}

export default function Upload() {
  useTitle('Upload a report');
  const nav = useNavigate();
  const { setPhase, reset } = useJob();
  const [cfg, setCfg] = useState<AppConfig>({ maxUploadMb: 60, accessCodeRequired: false });
  const [demos, setDemos] = useState<DemoSummary[] | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [consent, setConsent] = useState(false);
  const [code, setCode] = useState('');
  const [drag, setDrag] = useState(false);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    reset();
    api.getConfig().then(setCfg).catch(() => undefined);
    api.listDemos().then(setDemos).catch(() => setDemos([]));
  }, [reset]);

  async function pick(f: File | undefined | null) {
    if (!f) return;
    const problem = await checkPdf(f, cfg.maxUploadMb);
    setError(problem);
    setFile(problem ? null : f);
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    setDrag(false);
    void pick(e.dataTransfer.files?.[0]);
  }

  const needsCode = cfg.accessCodeRequired;
  const ready = !!file && consent && (!needsCode || code.trim().length > 0) && !busy;

  async function submit() {
    if (!file || !ready) return;
    setBusy(true);
    setError(null);
    setPhase('uploading');
    try {
      const { jobId } = await api.createJob(file, code.trim() || undefined);
      setPhase('analyzing');
      nav(`/analyzing/${jobId}`);
    } catch (e) {
      setPhase('error', e instanceof Error ? e.message : 'The upload failed.');
      setError(e instanceof Error ? e.message : 'The upload failed. Try again.');
      setBusy(false);
    }
  }

  return (
    <div className="page py-8 sm:py-12">
      <h1 className="font-display text-[clamp(2rem,5vw,3.25rem)] font-semibold leading-[1.05]">Upload an annual report</h1>
      <p className="prose-body mt-3">One PDF, up to {cfg.maxUploadMb} MB. Scanned reports are read with OCR, which adds a few minutes.</p>

      <div className="mt-8 grid gap-8 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <section aria-labelledby="up-h">
          <h2 id="up-h" className="sr-only">Choose a file</h2>
          <div
            onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
            onDragLeave={() => setDrag(false)}
            onDrop={onDrop}
            className={`rounded-2xl border-2 border-dashed p-6 text-center transition-colors sm:p-10 ${drag ? 'border-accent bg-accent/10' : 'border-line-strong bg-surface'}`}
          >
            {file ? (
              <div className="flex items-center justify-between gap-3 text-left">
                <div className="flex min-w-0 items-center gap-3">
                  <FileUp className="shrink-0 text-accent-ink" size={28} aria-hidden />
                  <div className="min-w-0">
                    <p className="truncate font-semibold">{file.name}</p>
                    <p className="text-sm text-ink3">{fileSize(file.size)}</p>
                  </div>
                </div>
                <button type="button" className="btn-quiet" onClick={() => { setFile(null); if (input.current) input.current.value = ''; }} aria-label="Remove file">
                  <X size={16} aria-hidden /> Remove
                </button>
              </div>
            ) : (
              <>
                <FileUp className="mx-auto text-accent-ink" size={34} aria-hidden />
                <p className="mt-3 text-lg font-semibold">Drop a PDF here</p>
                <p className="mt-1 text-sm text-ink3">or</p>
                <button type="button" className="btn-ghost mt-3" onClick={() => input.current?.click()}>Choose a file</button>
              </>
            )}
            <input ref={input} type="file" accept="application/pdf,.pdf" className="sr-only" tabIndex={-1} aria-label="Annual report PDF" onChange={(e) => void pick(e.target.files?.[0])} />
          </div>
          <div aria-live="polite">
            {error && (
              <p className="mt-3 flex items-start gap-2 rounded-xl border border-rose/50 bg-rose/10 p-3 text-sm text-ink" role="alert">
                <TriangleAlert size={18} className="mt-0.5 shrink-0 text-rose" aria-hidden /> {error}
              </p>
            )}
          </div>

          {needsCode && (
            <div className="mt-5">
              <label htmlFor="code" className="block text-sm font-semibold">Access code</label>
              <input id="code" value={code} onChange={(e) => setCode(e.target.value)} autoComplete="off" className="mt-1.5 min-h-[44px] w-full max-w-xs rounded-xl border border-line-strong bg-surface px-3 text-ink placeholder:text-ink3" placeholder="Required by this server" />
            </div>
          )}

          <label className="mt-6 flex cursor-pointer items-start gap-3 rounded-xl border border-line bg-surface p-4">
            <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} className="mt-1 h-5 w-5 shrink-0 accent-[rgb(59,107,255)]" />
            <span className="text-[15px] text-ink2">
              Text from this report is sent to a third-party AI service (Google Gemini) to write explanations. Don&rsquo;t upload confidential documents unless that is acceptable.
            </span>
          </label>

          <button type="button" className="btn-primary mt-5 w-full sm:w-auto" disabled={!ready} onClick={() => void submit()} style={!ready ? { opacity: 0.5, cursor: 'not-allowed' } : undefined}>
            {busy ? <><Loader2 className="animate-spin" size={18} aria-hidden /> Uploading</> : 'Analyse this report'}
          </button>
          {!ready && !busy && <p className="mt-2 text-sm text-ink3">{!file ? 'Choose a PDF to continue.' : !consent ? 'Tick the box above to continue.' : 'Enter the access code to continue.'}</p>}
        </section>

        <aside aria-labelledby="demo-h">
          <h2 id="demo-h" className="font-display text-xl font-semibold">Or open a demo report</h2>
          <p className="mt-1 text-sm text-ink3">No upload and nothing sent anywhere.</p>
          <ul className="mt-4 space-y-3">
            {demos === null && <li className="skeleton h-24" aria-label="Loading demo reports" />}
            {demos?.length === 0 && <li className="text-sm text-ink3">No demo reports are available right now.</li>}
            {demos?.map((d) => (
              <li key={d.id}>
                <Link to={`/report/${d.id}`} className="card card-pad block transition-colors hover:border-line-strong hover:bg-surface2">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <p className="font-display text-lg font-semibold">{d.company}</p>
                      <p className="text-sm text-ink3">{d.sector}</p>
                    </div>
                    <ZoneChip zone={zoneKey(d.zone)} />
                  </div>
                  <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-ink2">
                    <span className="num">Z&Prime; {num(d.zScore)}</span>
                    {d.sample && <span className="inline-flex items-center gap-1.5 text-ink3"><FlaskConical size={14} aria-hidden /> Sample data</span>}
                  </div>
                </Link>
              </li>
            ))}
          </ul>
          {USE_MOCK && <p className="mt-4 text-[13px] text-ink3">Demo mode: an uploaded file is not read. The run is simulated and ends on the Datadog sample.</p>}
        </aside>
      </div>
    </div>
  );
}
