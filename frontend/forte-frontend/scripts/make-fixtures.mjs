// Builds two DEV FIXTURES from the real sample (public/demo/datadog.json) so every UI state can be reviewed without a backend:
//   datadog-missing.json   one statement line removed + Z'' withheld  (exercises the missing-fields form)
//   datadog-statuses.json  one movement per RAG status + AI suggestions (exercises every status chip)
// Numbers come from the real Datadog lines. Anything that is not from the report is labelled PLACEHOLDER in the text itself.
// Run: node scripts/make-fixtures.mjs
import { readFileSync, writeFileSync } from 'node:fs';

const root = new URL('../public/demo/', import.meta.url);
const base = JSON.parse(readFileSync(new URL('datadog.json', root), 'utf8'));
const line = (key) => [...base.statements.balanceSheet, ...base.statements.income].find((l) => l.key === key);

// ---------------------------------------------------------------- missing-field fixture
{
  const r = structuredClone(base);
  r.jobId = 'demo-missing';
  r.sampleNote =
    "DEV FIXTURE: the real Datadog sample with the 'Retained earnings' line removed and the Z″ withheld, to exercise the missing-fields form. Not a real pipeline result.";
  r.statements.balanceSheet = r.statements.balanceSheet.filter((l) => l.key !== 'retained_earnings');
  r.missingFields = [
    {
      field: 'retained_earnings',
      label: 'Retained earnings',
      whyNeeded: "Needed for the Altman Z″: X2 = retained earnings / total assets.",
    },
  ];
  r.zscore = {
    value: null,
    zone: null,
    priorValue: null,
    priorZone: null,
    components: [],
    approximations: [],
    withheldReason: "Z″ cannot be computed: 'Retained earnings' was not found in the extracted statements.",
    notApplicableReason: null,
  };
  writeFileSync(new URL('datadog-missing.json', root), JSON.stringify(r, null, 2));
}

// ---------------------------------------------------------------- all-statuses fixture
{
  const r = structuredClone(base);
  r.jobId = 'demo-statuses';
  r.sampleNote =
    'DEV FIXTURE: figures are the real Datadog lines, but every explanation, quote and suggestion except Revenue is PLACEHOLDER text written to preview each status. None of it comes from the report.';
  const mv = (key, label, extra) => {
    const l = line(key);
    return {
      metric: key,
      label,
      fromYear: 2024,
      toYear: 2025,
      prior: l.prior,
      current: l.current,
      delta: l.current - l.prior,
      changePct: l.changePct,
      swing: null,
      explanation: null,
      quotes: [],
      unexplainedPart: null,
      viaComponents: false,
      flags: [],
      ...extra,
    };
  };
  const revenue = base.rag.movements.find((m) => m.metric === 'revenue');
  r.rag = {
    status: 'ready',
    explained: 2,
    total: 6,
    movements: [
      revenue,
      mv('cash', 'Cash and cash equivalents', {
        status: 'partial',
        explanation: 'PLACEHOLDER (partial): the passage names one use of cash but does not account for the whole decrease.',
        quotes: [
          { text: 'PLACEHOLDER cause quote, not from the report. It states part of the reason.', page: 65, section: 'Placeholder section', role: 'cause', verification: 'verified' },
          { text: 'PLACEHOLDER context quote, not from the report. It gives background and is shown dimmed.', page: 56, section: 'Placeholder section', role: 'context', verification: 'verified-auto-cited' },
          { text: 'PLACEHOLDER unrelated passage, not from the report. It sits behind the "Show other passages" toggle.', page: 54, section: 'Placeholder section', role: 'unrelated', verification: 'verified' },
        ],
        unexplainedPart: 'The verified evidence supports only part of the movement.',
        flags: ['PLACEHOLDER flag: wording not found in the quotes: "redeployed". Check against the report.'],
        modelNote: 'PLACEHOLDER model note: the cited text covers marketable securities but not the full change.',
      }),
      mv('total_assets', 'Total assets', {
        status: 'indirect',
        viaComponents: true,
        explanation: 'PLACEHOLDER (indirect): the report does not explain total assets directly. The movement is explained through its largest components below.',
        quotes: [{ text: 'PLACEHOLDER component quote, not from the report.', page: 65, section: 'Placeholder section', role: 'cause', verification: 'verified' }],
        unexplainedPart: 'The evidence is a related driver but does not directly explain the metric movement.',
        components: ['total_current_assets', 'cash'].map((k) => {
          const l = line(k);
          return { label: l.label, prior: l.prior, current: l.current, changePct: l.changePct, status: k === 'cash' ? 'partial' : 'verified' };
        }),
      }),
      mv('net_income', 'Net income', {
        status: 'unverified',
        flags: ['PLACEHOLDER: the model proposed an explanation, but its quote was not found word-for-word in the report.'],
      }),
      mv('total_liabilities', 'Total liabilities', { status: 'insufficient_evidence' }),
      mv('cogs', 'Cost of revenue', { status: 'llm_error' }),
    ],
    suggestions: [
      { metric: 'net_income', text: 'PLACEHOLDER suggestion: a hypothesis built from the reported numbers only. It is not evidence.' },
      { metric: 'total_liabilities', text: 'PLACEHOLDER suggestion: a second hypothesis, shown only so the block can be reviewed.' },
    ],
    notes: ['PLACEHOLDER fixture: 6 movements, one per status. Suggestions are never counted as explained.'],
  };
  writeFileSync(new URL('datadog-statuses.json', root), JSON.stringify(r, null, 2));
}

// ---------------------------------------------------------------- demo index: dev fixtures are hidden from the Upload page
const index = JSON.parse(readFileSync(new URL('index.json', root), 'utf8')).filter((d) => !d.hidden);
index.push(
  { id: 'demo-missing', file: 'datadog-missing.json', company: 'Datadog, Inc. (fixture: missing field)', sector: 'Tech/SaaS', zone: null, zScore: null, sample: true, hidden: true },
  { id: 'demo-statuses', file: 'datadog-statuses.json', company: 'Datadog, Inc. (fixture: every status)', sector: 'Tech/SaaS', zone: 'safe', zScore: 5.11, sample: true, hidden: true },
);
writeFileSync(new URL('index.json', root), JSON.stringify(index, null, 2) + '\n');
console.log('fixtures written; index entries:', index.map((d) => d.id).join(', '));
