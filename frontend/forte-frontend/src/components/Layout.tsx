import { useEffect } from 'react';
import { Link, NavLink, Outlet, useLocation, useMatch } from 'react-router-dom';
import { Download, FilePlus2 } from 'lucide-react';
import { useJob, useUi } from '../store/useJob';
import { readForcedZone, ZONES } from '../lib/zone';

export function Brand({ small = false }: { small?: boolean }) {
  return (
    <Link to="/" className="group inline-flex items-center gap-2.5 rounded-lg" aria-label="FORTE home">
      <span className="grid h-9 w-9 place-items-center rounded-lg border border-accent/70 bg-surface font-display text-lg font-bold text-ink" aria-hidden>F</span>
      <span className="leading-tight">
        <span className="block font-display text-lg font-semibold tracking-tight">FORTE</span>
        {!small && <span className="hidden text-[11px] text-ink3 sm:block">Financial Observation, Reporting &amp; Trend Evaluation</span>}
      </span>
    </Link>
  );
}

function downloadJson(name: string, data: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function Layout() {
  const loc = useLocation();
  const onReport = useMatch('/report/:jobId/*');
  const report = useJob((s) => s.report);
  const { zone, forced } = useUi();
  const effective = zone ?? (forced ?? null);

  // dev-only ?zone= preview on routes that have no data (the report pages apply it themselves)
  useEffect(() => {
    if (!onReport) useUi.getState().setZone(null, readForcedZone(loc.search));
  }, [loc.pathname, loc.search, onReport]);

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [loc.pathname]);

  return (
    <div data-zone={effective ?? undefined} className="flex min-h-screen flex-col">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-50 focus:rounded-lg focus:bg-accent focus:px-4 focus:py-2 focus:text-white">
        Skip to content
      </a>
      <header className={`sticky top-0 z-30 border-b backdrop-blur ${effective ? 'zone-header bg-bg/85' : 'border-line bg-bg/85'}`}>
        <div className="page flex h-16 items-center justify-between gap-3">
          <Brand />
          <nav className="flex items-center gap-1" aria-label="Main">
            {forced && (
              <span className="chip mr-1 hidden border-dashed text-ink2 sm:inline-flex" title="Developer preview: ?zone= is forcing the zone colours">
                Zone preview: {ZONES[forced].label}
              </span>
            )}
            {onReport && report && (
              <button type="button" className="btn-quiet" onClick={() => downloadJson(`forte-report-${report.jobId}.json`, report)}>
                <Download size={16} aria-hidden /> <span className="hidden sm:inline">Download JSON</span><span className="sm:hidden">JSON</span>
              </button>
            )}
            <NavLink to="/about" className="btn-quiet">About</NavLink>
            <NavLink to="/upload" className="btn-quiet">
              <FilePlus2 size={16} aria-hidden /> New report
            </NavLink>
          </nav>
        </div>
      </header>
      {forced && <p className="border-b border-dashed border-line-strong bg-surface px-4 py-1.5 text-center text-[12px] text-ink2 sm:hidden">Zone preview: {ZONES[forced].label}</p>}
      <main id="main" className="flex-1" tabIndex={-1}>
        <Outlet />
      </main>
      <footer className="border-t border-line py-6">
        <div className="page flex flex-col gap-1 text-[13px] text-ink3 sm:flex-row sm:items-center sm:justify-between">
          <span>FORTE reads annual reports and withholds anything it cannot verify.</span>
          <span>A screening signal, not a prediction, advice or guarantee.</span>
        </div>
      </footer>
    </div>
  );
}
