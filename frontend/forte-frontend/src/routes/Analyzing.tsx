import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { Check, TriangleAlert } from 'lucide-react';
import { api } from '../api';
import { ScanDoodle } from '../components/Doodle';
import { mmss } from '../lib/format';
import { useInterval, usePrefersReducedMotion, useTitle } from '../lib/hooks';
import { useJob } from '../store/useJob';
import type { JobStatus } from '../types/report';

const STEPS = [
  { stage: 'finding_pages', title: 'Finding the financial statements' },
  { stage: 'reading_tables', title: 'Reading the tables (7 readers voting)' },
  { stage: 'validating_scoring', title: 'Checking the numbers and scoring' },
  { stage: 'reading_commentary', title: 'Reading the commentary and verifying quotes' },
] as const;

const ordinal = (n: number) => (n === 1 ? '1st' : n === 2 ? '2nd' : n === 3 ? '3rd' : `${n}th`);

export default function Analyzing() {
  useTitle('Analysing');
  const { jobId = '' } = useParams();
  const nav = useNavigate();
  const reduced = usePrefersReducedMotion();
  const setPhase = useJob((s) => s.setPhase);
  const [status, setStatus] = useState<JobStatus | null>(null);
  const [failures, setFailures] = useState(0);
  const [elapsed, setElapsed] = useState(0);
  const startedAt = useRef<number | null>(null);
  const done = useRef(false);

  const poll = useCallback(async () => {
    try {
      const s = await api.getJob(jobId);
      setFailures(0);
      setStatus(s);
      if (startedAt.current == null) startedAt.current = Date.now() - s.elapsedSeconds * 1000;
      if (s.state === 'error') {
        done.current = true;
        setPhase('error', s.error ?? s.message);
      } else if (s.extractionReady && !done.current) {
        // the dashboard opens as soon as the numbers are ready; the explanations section fills in on its own
        done.current = true;
        nav(`/report/${jobId}`, { replace: true });
      }
    } catch {
      setFailures((n) => n + 1);
    }
  }, [jobId, nav, setPhase]);

  useEffect(() => {
    setPhase('analyzing');
    done.current = false;
    startedAt.current = null;
    void poll();
  }, [poll, setPhase]);

  const current = status?.stageIndex ?? 1;
  const failed = status?.state === 'error';

  useInterval(poll, 2000, !failed);
  useInterval(() => { if (startedAt.current != null && !failed) setElapsed((Date.now() - startedAt.current) / 1000); }, 1000, !failed);

  return (
    <div className="page py-8 sm:py-14">
      <div className="mx-auto grid max-w-4xl items-center gap-8 md:grid-cols-[minmax(0,1fr)_minmax(0,18rem)]">
        <section aria-live="polite">
          <h1 className="font-display text-[clamp(1.75rem,4vw,2.75rem)] font-semibold leading-[1.1]">{failed ? 'This report could not be analysed' : 'Reading your report'}</h1>

          {failed ? (
            <div className="mt-6 rounded-2xl border border-rose/50 bg-rose/10 p-5" role="alert">
              <p className="flex items-start gap-2.5 text-ink"><TriangleAlert className="mt-0.5 shrink-0 text-rose" size={20} aria-hidden /> {status?.error ?? status?.message ?? 'Something went wrong while reading the file.'}</p>
              <p className="mt-3 text-sm text-ink2">Common causes: a scanned PDF with no readable text, a file that is not an annual report, or a report with no financial statements in it.</p>
              <Link to="/upload" className="btn-primary mt-5">Try another file</Link>
            </div>
          ) : (
            <>
              <ol className="mt-6 space-y-3" aria-label="Progress">
                {STEPS.map((s, i) => {
                  const n = i + 1;
                  const state = n < current ? 'done' : n === current ? 'active' : 'todo';
                  return (
                    <li key={s.stage} className="flex items-start gap-3" aria-current={state === 'active' ? 'step' : undefined}>
                      <span className={`mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-full border text-sm font-semibold ${state === 'done' ? 'border-mint bg-mint/15 text-mint' : state === 'active' ? 'border-accent-ink bg-accent/20 text-ink' : 'border-line-strong text-ink3'}`}>
                        {state === 'done' ? <Check size={16} aria-hidden /> : n}
                      </span>
                      <span className={state === 'todo' ? 'text-ink3' : 'text-ink'}>
                        {s.title}
                        {state === 'done' && <span className="sr-only"> (done)</span>}
                        {state === 'active' && (
                          <span className="mt-1.5 block h-1 w-40 max-w-full overflow-hidden rounded-full bg-line" aria-hidden>
                            {/* indeterminate on purpose: the backend sends a stage, never a percentage */}
                            <span className={`block h-full w-1/3 rounded-full bg-accent-ink ${reduced ? '' : 'animate-[slide_1.4s_ease-in-out_infinite]'}`} />
                          </span>
                        )}
                      </span>
                    </li>
                  );
                })}
              </ol>

              <p className="mt-6 text-ink2">{status?.message ?? 'Starting'}</p>
              {status?.queuePosition != null && status.queuePosition > 0 && <p className="mt-1 text-ink2">You&rsquo;re {ordinal(status.queuePosition)} in line. Jobs run one at a time.</p>}
              <p className="num mt-4 font-mono text-sm text-ink3">Elapsed {mmss(elapsed)}</p>
              <p className="mt-2 max-w-prose70 text-sm text-ink3">This can take several minutes. You can leave and come back with this link.</p>
              {failures >= 2 && <p className="mt-3 text-sm text-amber" role="status">Can&rsquo;t reach the server right now. Still trying every 2 seconds.</p>}
            </>
          )}
        </section>
        <div className="mx-auto w-full max-w-[18rem]">
          <ScanDoodle ticks={failed ? 0 : (current - 1) * 3} still={reduced || failed} className="h-auto w-full" />
        </div>
      </div>
      <style>{`@keyframes slide { 0% { transform: translateX(-100%); } 100% { transform: translateX(400%); } }`}</style>
    </div>
  );
}
