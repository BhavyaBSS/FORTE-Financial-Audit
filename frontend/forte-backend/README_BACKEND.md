# FORTE API (FastAPI adapter)

Wraps `forte.py` / `forte_forecast.py` and returns the JSON the frontend expects (`../forte-frontend/src/types/report.ts`).

```bash
pip install -r requirements.txt
# put forte.py, forte_forecast.py, forte_benchmark_dataset.xlsx and Forecasting_Dataset.xlsx next to where you start uvicorn (or on PYTHONPATH)
export FORTE_LLM=my_llm:ask          # module:function that your notebook uses as llm_fn
uvicorn forte_api.main:app --port 8000
# frontend:  VITE_USE_MOCK=false npm run dev   (proxies /api to :8000)
pytest                                # adapter tests on a synthetic fixture
```

Env: `FORTE_DATA_DIR`, `FORTE_MAX_UPLOAD_MB` (60), `FORTE_ACCESS_CODE` (empty = none), `FORTE_CORS`, `FORTE_BENCH_XLSX`, `FORTE_DEMO_DIR`.

## Read this before trusting it

I wrote the adapter from the output keys and function signatures I noted from `forte.py` v7.11, but the source files were not on disk when I wrote it, and it has only been tested against a **synthetic** result (invented numbers, in `tests/`). It has never run on a real PDF. Every assumption is marked `VERIFY` in the code. Run it once on the Datadog PDF and diff the report against `forte-frontend/public/demo/datadog.json`; mismatches will show up in these places:

| Where | Assumption to confirm |
|---|---|
| `adapter.py` docstring | exact nesting of `financials`, `field_status`, `provenance`, `validation`, `ratios`, `interpretations` |
| `pipeline.run` | `run_forte(pdf, llm_fn, out_dir)` argument order |
| `pipeline.apply_manual` | `set_value(result, field, year, value)` then a re-validate/rescore function |
| `pipeline.benchmark` | the dict returned by `benchmark()` and how a tier override is passed |
| `pipeline.rows_from_frame` | column names of the forecast DataFrame (`target`, `FY{t}`, low/high, skill) and where the scorecard numbers live |

## Small additions to forte.py the UI needs

1. **Quote role** (`cause` / `context` / `unrelated`) per quote. Without it every quote is shown as `context`.
2. **Stage hook**: accept `progress(stage)` in `run_forte` and call it with `finding_pages`, `reading_tables`, `validating_scoring`, `reading_commentary`. Without it the progress screen shows only the stages the API can see.
3. **Commentary after numbers**: if `run_forte` can return before the commentary, expose the commentary as a second step. Today the API reports `ragStatus: ready` only when everything is done, so the dashboard opens later but never shows a half-written report.
4. **Retry hook** for `POST /rag/retry` (currently answers 501 so the UI shows an honest error).
5. Per-line `sourceLabel` (the label as printed in the PDF) if `provenance` does not already carry it.

Jobs are held in memory and run one at a time; restart loses them. Page images are rendered on demand with PyMuPDF at 723 px width (page numbers are 1-based PDF pages, as in the sample).
