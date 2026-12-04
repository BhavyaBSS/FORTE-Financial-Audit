# FORTE — Financial Observation, Reporting & Trend Evaluation

**FORTE** is an end-to-end annual-report auditing, financial analysis, peer-benchmarking, and forecasting system. Given a company's annual report PDF, it:

1. **Extracts Financial Statements** (`forte.py`): Performs selective Tesseract OCR on garbled/scanned pages, locates balance-sheet and income-statement pages, and runs multi-strategy table parsing (geometry-aligned PyMuPDF columns, pdfplumber tables, text lines/columns, and Camelot) with majority voting and accounting-identity gap filling.
2. **Validates & Scores Health** (`forte.py`): Verifies accounting identities, detects YoY column anomalies, computes financial ratios and the **Altman Z″** score (`Safe` / `Grey` / `Distress`), and withholds unreliable outputs when hard checks fail.
3. **Explains Movements with Quote-Verified RAG** (`forte.py`): Chunks narrative sections, retrieves evidence via hybrid dense (`BAAI/bge-small-en-v1.5` + FAISS) and phrase-bigram + sliding-window BM25 search, generates explanations via Gemini/Groq, verifies every quote and number against the source text, and runs an independent LLM judge + component-bridge fallback.
4. **Benchmarks & Forecasts** (`forte.py`, `forte_forecast.py`): Profiles sector and USD revenue tier against peer companies (`forte_benchmark_dataset.xlsx`) and forecasts next-year financials using trained XGBoost models (`forte_forecast_model.joblib`) with 80% cross-conformal prediction intervals.

---

## Repository Structure

```text
├── frontend/
│   ├── forte-backend/          # FastAPI server, FORTE extraction/RAG engine & XGBoost forecaster
│   │   ├── forte.py            # Core PDF extraction, validation, Altman Z'', RAG & benchmarking
│   │   ├── forte_forecast.py   # XGBoost training & conformal forecasting module
│   │   ├── forte_api/          # FastAPI app (main.py, pipeline.py, adapter.py)
│   │   ├── tests/              # Adapter & API tests (pytest)
│   │   ├── requirements.txt    # Python dependencies
│   │   └── .env.example        # Environment variable template
│   └── forte-frontend/         # React 18 + TypeScript + Vite + Tailwind web dashboard
│       ├── src/                # Routes, components, API client, Zustand store
│       ├── public/demo/        # Sample fixture assets
│       └── .env.example        # Frontend environment template
└── docs/                       # Research paper, SRS, presentation, and Colab notebook
```

---

## Quick Start

### 1. Backend (`frontend/forte-backend`)

```bash
cd frontend/forte-backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env and add GEMINI_API_KEY or GROQ_API_KEY

uvicorn forte_api.main:app --port 8000
```

Run backend tests:
```bash
python -m pytest
```

### 2. Frontend (`frontend/forte-frontend`)

```bash
cd frontend/forte-frontend
npm install
VITE_USE_MOCK=false npm run dev
```

Open **http://localhost:5173** (Vite proxies `/api` requests to `http://localhost:8000`).
