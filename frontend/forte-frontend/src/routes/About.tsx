import { useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeft, ArrowRight, CheckCircle2, Gauge, Quote, Rocket, Scale, ScanLine, ShieldCheck } from 'lucide-react';
import { StatusChip } from '../components/StatusChip';
import { STATUS } from '../lib/status';
import { Z_DISTRESS_BELOW, Z_SAFE_ABOVE } from '../lib/zone';
import { useTitle } from '../lib/hooks';
import type { MovementStatus } from '../types/report';

/** The table readers FORTE runs on every statement page, in the order forte.py tries them. */
const READERS = [
  { name: 'Camelot lattice', does: 'Follows the drawn lines of a ruled table.' },
  { name: 'Camelot stream', does: 'Uses whitespace when a table has no drawn lines.' },
  { name: 'pdfplumber', does: 'Finds table cells with a second, independent detector.' },
  { name: 'Text lines', does: 'Reads each line of page text and splits the label from its numbers.' },
  { name: 'PyMuPDF lines', does: 'Groups neighbouring words into statement lines.' },
  { name: 'Text columns', does: 'Finds the gap between the label column and the number columns.' },
  { name: 'PyMuPDF columns', does: 'Finds that column gap again from word positions.' },
];

const CHECKS = [
  'Assets = liabilities + equity',
  'Gross profit = revenue − cost of sales',
  'Current assets ≤ total assets',
  'Revenue is positive',
  'Both statements come from the same set of accounts',
  'Every required line is present',
];

const SECTORS = ['Tech/SaaS', 'E-commerce', 'Manufacturing', 'Healthcare/Pharma', 'Financial Services/Fintech', 'Consumer Goods & Food', 'Retail', 'Energy/Utilities', 'Media & Telecom', 'Transport & Logistics'];

const STATUS_ORDER: MovementStatus[] = ['verified', 'partial', 'indirect', 'unverified', 'insufficient_evidence', 'llm_error'];

function Section({ icon, title, children, visual }: { icon: ReactNode; title: string; children: ReactNode; visual: ReactNode }) {
  return (
    <section className="grid gap-6 border-t border-line py-10 first:border-t-0 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)] lg:gap-12 lg:py-14">
      <div>
        <div className="mb-4 grid h-11 w-11 place-items-center rounded-xl border border-line-strong bg-surface2 text-accent-ink" aria-hidden>
          {icon}
        </div>
        <h2 className="font-display text-2xl font-semibold sm:text-3xl">{title}</h2>
        <div className="prose-body mt-3 space-y-3">{children}</div>
      </div>
      <div className="card card-pad self-start">{visual}</div>
    </section>
  );
}

function ReaderPicker() {
  const [i, setI] = useState(0);
  const r = READERS[i];
  return (
    <div>
      <p className="label mb-3">The readers (pick one)</p>
      <div role="tablist" aria-label="Table readers" className="flex flex-wrap gap-2">
        {READERS.map((x, k) => (
          <button
            key={x.name}
            role="tab"
            aria-selected={k === i}
            onClick={() => setI(k)}
            className={`min-h-[40px] rounded-lg border px-3 text-sm font-medium transition-colors ${k === i ? 'border-accent bg-accent text-white' : 'border-line-strong text-ink2 hover:bg-surface2'}`}
          >
            {x.name}
          </button>
        ))}
      </div>
      <div role="tabpanel" className="mt-4 rounded-xl border-l-2 border-mint bg-surface2 p-4">
        <p className="text-sm text-ink3">Reader {i + 1} of {READERS.length}</p>
        <p className="mt-1 text-ink">{r.does}</p>
      </div>
      <p className="mt-4 text-sm text-ink3">
        A figure is accepted when at least two readers agree. If they split, the line is marked <span className="font-semibold text-amber">check</span>, not guessed.
      </p>
    </div>
  );
}

function ZScale() {
  return (
    <div>
      <div className="flex h-3 overflow-hidden rounded-full" aria-hidden>
        <div className="flex-1" style={{ background: 'rgb(var(--zone-distress))' }} />
        <div className="flex-1" style={{ background: 'rgb(var(--zone-grey))' }} />
        <div className="flex-1" style={{ background: 'rgb(var(--zone-safe))' }} />
      </div>
      <div className="mt-3 grid grid-cols-3 text-sm">
        <span><span className="font-semibold" style={{ color: 'rgb(var(--zone-distress))' }}>Distress</span><br /><span className="text-ink3">below {Z_DISTRESS_BELOW}</span></span>
        <span className="text-center"><span className="font-semibold" style={{ color: 'rgb(var(--zone-grey))' }}>Grey</span><br /><span className="text-ink3">{Z_DISTRESS_BELOW} to {Z_SAFE_ABOVE}</span></span>
        <span className="text-right"><span className="font-semibold" style={{ color: 'rgb(var(--zone-safe))' }}>Safe</span><br /><span className="text-ink3">above {Z_SAFE_ABOVE}</span></span>
      </div>
      <p className="mt-4 font-mono text-[13px] leading-relaxed text-ink2">Z&Prime; = 6.56&middot;X1 + 3.26&middot;X2 + 6.72&middot;X3 + 1.05&middot;X4</p>
      <p className="mt-1 text-sm text-ink3">Working capital, retained earnings and operating income over assets, plus equity over liabilities.</p>
    </div>
  );
}

export default function About() {
  useTitle('What we do');
  return (
    <div className="page py-8 sm:py-12">
      <Link to="/" className="btn-quiet -ml-2.5"><ArrowLeft size={16} aria-hidden /> Back</Link>
      <h1 className="mt-4 max-w-[20ch] font-display text-[clamp(2rem,5vw,3.5rem)] font-semibold leading-[1.05]">What FORTE does with an annual report</h1>
      <p className="prose-body mt-4 text-lg">It reads the statements, checks them, explains what moved using the report&rsquo;s own words, and says plainly what it could not verify.</p>

      <div className="mt-8">
        <Section icon={<ScanLine size={22} />} title="Extraction with voting" visual={<ReaderPicker />}>
          <p>Several independent table readers read the statements. A number is accepted only when at least two agree.</p>
          <p>Disagreements are flagged &ldquo;check&rdquo;. They are never guessed.</p>
        </Section>

        <Section
          icon={<ShieldCheck size={22} />}
          title="Validation"
          visual={
            <ul className="space-y-2.5">
              {CHECKS.map((c) => (
                <li key={c} className="flex items-start gap-2.5 text-ink">
                  <CheckCircle2 size={18} className="mt-0.5 shrink-0 text-mint" aria-hidden />
                  <span>{c}</span>
                </li>
              ))}
              <li className="pt-1 text-sm text-ink3">These are the checks FORTE runs. A failed hard check withholds the score and the explanations.</li>
            </ul>
          }
        >
          <p>Accounting identities are checked automatically: assets = liabilities + equity, gross profit = revenue &minus; cost, and more.</p>
        </Section>

        <Section
          icon={<Quote size={22} />}
          title="Verified explanations"
          visual={
            <div>
              <p className="label mb-3">Every explanation ends in one of these</p>
              <ul className="space-y-3">
                {STATUS_ORDER.map((s) => (
                  <li key={s} className="flex flex-col gap-1.5 sm:flex-row sm:items-center sm:gap-3">
                    <span className="shrink-0 sm:w-[17rem]"><StatusChip status={s} /></span>
                    <span className="text-sm text-ink2">{STATUS[s].help}</span>
                  </li>
                ))}
              </ul>
            </div>
          }
        >
          <p>An AI reads the report&rsquo;s commentary to explain why each line moved. The code then checks every quote word-for-word against the PDF.</p>
          <p>Anything it can&rsquo;t verify is withheld.</p>
        </Section>

        <Section icon={<Gauge size={22} />} title="Altman Z″" visual={<ZScale />}>
          <p>A published formula, not AI, that scores financial health: Safe above {Z_SAFE_ABOVE}, Grey {Z_DISTRESS_BELOW} to {Z_SAFE_ABOVE}, Distress below {Z_DISTRESS_BELOW}.</p>
          <p>It uses book equity and was written for non-financial companies, so FORTE flags banks and insurers.</p>
        </Section>

        <Section
          icon={<Scale size={22} />}
          title="Benchmarking"
          visual={
            <div>
              <p className="label mb-3">Ten sectors, three size tiers</p>
              <div className="flex flex-wrap gap-2">
                {SECTORS.map((s) => <span key={s} className="chip">{s}</span>)}
              </div>
              <p className="mt-4 text-sm text-ink2">Tier is set by revenue in US dollars: Low under $70M, High from $750M, Mid in between.</p>
            </div>
          }
        >
          <p>Compare the company against same-sector, similar-size peers from a sourced peer workbook.</p>
          <p>Each ratio is compared with the same ratio of the peers, and the peer count and reliability are always shown.</p>
        </Section>

        <Section
          icon={<Rocket size={22} />}
          title="Forecast"
          visual={
            <div className="space-y-3 text-sm text-ink2">
              <p><span className="font-semibold text-ink">80% range.</span> The real number should land inside it about four times in five.</p>
              <p><span className="font-semibold text-ink">Published track record.</span> Each item shows how often the model beat &ldquo;next year equals this year&rdquo; when tested on a later year than it learned from.</p>
              <p><span className="font-semibold text-ink">Withheld when unsafe.</span> No forecast if the numbers failed a check or the company is too small.</p>
            </div>
          }
        >
          <p>A statistical projection of next year with an 80% range and a published track record.</p>
        </Section>
      </div>

      <div className="flex flex-col items-start gap-3 border-t border-line pt-8 sm:flex-row sm:items-center">
        <Link to="/upload" className="btn-primary">Let&rsquo;s go <ArrowRight size={18} aria-hidden /></Link>
        <Link to="/" className="btn-quiet"><ArrowLeft size={16} aria-hidden /> Back</Link>
      </div>
    </div>
  );
}
