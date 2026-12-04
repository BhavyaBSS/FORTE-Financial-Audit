# FORTE frontend

React 18 + Vite + TypeScript (strict) + Tailwind. Reads a FORTE report (extracted statements, validation checks, Altman Z″, verified explanations, benchmark, forecast) and shows it honestly: gaps and failures are displayed, never hidden.

```bash
npm install
npm run dev        # http://localhost:5173, runs fully on the bundled Datadog sample (mock mode)
npm run build      # static output in dist/ (relative base, works from any folder; HashRouter)
```

## Environment (`.env`, see `.env.example`)

| Variable | Default | Meaning |
|---|---|---|
| `VITE_USE_MOCK` | `true` | `true`: no backend needed, uses `public/demo/*.json`. `false`: calls the FORTE API. |
| `VITE_API_BASE` | empty | Base URL of the API in production builds (empty = same origin). |
| `VITE_DEV_PROXY` | `http://localhost:8000` | Where `npm run dev` proxies `/api` when mock mode is off. |
| `VITE_ENABLE_ZONE_PREVIEW` | unset | Dev builds always allow `?zone=safe\|grey\|distress\|unknown` on any route to preview the zone colours. Set `true` to allow it in a production build. |

Mock mode is honest about itself: an uploaded file is not read, and the report is labelled as the Datadog sample. Manual entry returns a fixed answer and says so. Benchmark for another sector/tier says it needs the API.

## Adding a demo

1. Put a report JSON (same shape as `public/demo/datadog.json`, see `src/types/report.ts`) in `public/demo/`.
2. Register it in `public/demo/index.json` (`id`, `company`, `sector`, `zone`, `zScore`, `sample`, `file`). Add `"hidden": true` to keep it off the Upload page (the `demo-missing` and `demo-statuses` entries are dev fixtures for states the real sample does not hit; their placeholder text is marked as such).
3. Optional page images: `public/demo/pages/<name>/p<PDF page number>.png` and list the numbers in `pagesAvailable`.

Never invent financial data: any extra fixture must have `"sample": true`.

## API the app calls (mock mode off)

`GET /api/config` · `GET /api/demos` · `POST /api/jobs` (multipart `file`, optional `access_code`) · `GET /api/jobs/{id}` (poll every 2 s) · `GET /api/jobs/{id}/report` · `POST /api/jobs/{id}/manual` · `GET /api/jobs/{id}/benchmark?sector=&tier=` · `GET /api/jobs/{id}/forecast` · `POST /api/jobs/{id}/rag/retry` · `GET /api/jobs/{id}/page/{n}.png`

A FastAPI implementation lives in `../forte-backend`. Money in the JSON is always in full currency units; the UI formats it (`$3.43B`).

## Contract extensions beyond the original spec

- `GET /api/config` returns `{ maxUploadMb, accessCodeRequired }` (the app falls back to 60 MB / no code if it is missing).
- `Movement.components[]` (optional) feeds the table shown when `viaComponents` is true.
- `DemoSummary.hidden`, `.file`, `.note` (mock mode only).

## Design

Dark theme with the Z″ zone colours (safe / grey / distress / unknown). Every colour signal also has a word and an icon. Tokens are RGB triplets in `src/index.css`; change the look there. Reduced motion is respected. Layouts are checked at 360 px with no horizontal scroll.
