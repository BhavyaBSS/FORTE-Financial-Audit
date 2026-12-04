import { Link } from 'react-router-dom';
import { ArrowRight } from 'lucide-react';
import { ScanDoodle } from '../components/Doodle';
import { useTitle, usePrefersReducedMotion } from '../lib/hooks';

export default function Landing() {
  useTitle('Analyse an annual report');
  const reduced = usePrefersReducedMotion();
  return (
    <div className="page grid min-h-[calc(100vh-4rem-5.5rem)] items-center gap-10 py-10 lg:grid-cols-[1.1fr_0.9fr] lg:py-16">
      <section>
        <h1 className="max-w-[16ch] font-display text-[clamp(2.5rem,7vw,4.75rem)] font-semibold leading-[1.02] tracking-tight">
          Ready to analyse your company?
        </h1>
        <p className="mt-5 max-w-prose70 text-lg text-ink2">Reads the annual report. Checks the numbers. Shows its sources.</p>
        <div className="mt-8 flex flex-col gap-3 sm:flex-row">
          <Link to="/upload" className="btn-primary">
            Yes, let&rsquo;s go <ArrowRight size={18} aria-hidden />
          </Link>
          <Link to="/about" className="btn-ghost">
            What do we do?
          </Link>
        </div>
        <p className="mt-6 text-[15px] text-ink3">
          Just looking?{' '}
          <Link to="/report/demo-datadog" className="text-accent-ink underline decoration-accent-ink/40 underline-offset-4 hover:decoration-accent-ink">
            Try the Datadog demo report
          </Link>
        </p>
      </section>
      <div className="mx-auto w-full max-w-[420px]" aria-hidden={false}>
        <ScanDoodle still={reduced} className="h-auto w-full" />
      </div>
    </div>
  );
}
