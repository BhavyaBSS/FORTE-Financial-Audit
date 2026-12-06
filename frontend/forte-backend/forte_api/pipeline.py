"""
The only module that imports research code (forte.py, forte_forecast.py). Imports are lazy so the API starts cleanly.
"""
from __future__ import annotations

import copy
import importlib
import inspect
import os
import sys
from pathlib import Path
from typing import Callable

from . import adapter

Progress = Callable[[str], None]  # finding_pages | reading_tables | validating_scoring | reading_commentary | done

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

_FORECAST_BUNDLE = None
_FORECAST_BUNDLE_PATH: Path | None = None
_EMBEDDER = None
_EMBEDDER_TRIED = False

_ITEM_TO_KEY = {
    "Revenue": "revenue",
    "Total assets": "total_assets",
    "Operating income": "operating_income",
    "Net income": "net_income",
    "Total equity": "total_equity",
    "Total liabilities": "total_liabilities",
}


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
        env_path = BACKEND_ROOT / ".env"
        if env_path.exists():
            load_dotenv(env_path, override=False)
    except Exception:
        pass


def _forte():
    return importlib.import_module("forte")


def _get_embedder():
    global _EMBEDDER, _EMBEDDER_TRIED
    if not _EMBEDDER_TRIED:
        _EMBEDDER_TRIED = True
        _load_dotenv()
        try:
            _EMBEDDER = _forte().Embedder()
        except Exception:
            _EMBEDDER = None
    return _EMBEDDER


def _llm_fn():
    """Load llm_fn from FORTE_LLM=module:func, else GEMINI_API_KEY / GROQ_API_KEY via forte.make_llm."""
    _load_dotenv()
    spec = os.environ.get("FORTE_LLM", "").strip()
    if spec:
        mod, fn = spec.split(":", 1)
        return getattr(importlib.import_module(mod), fn)
    forte = _forte()
    if os.environ.get("GEMINI_API_KEY"):
        return forte.make_llm("gemini")
    if os.environ.get("GROQ_API_KEY"):
        return forte.make_llm("groq")
    return None


def run(pdf: Path, out_dir: Path, progress: Progress) -> dict:
    forte = _forte()
    kwargs: dict = {}
    params = inspect.signature(forte.run_forte).parameters
    if "progress" in params:
        kwargs["progress"] = progress
    else:
        progress("reading_tables")
    if "show_summary" in params:
        kwargs["show_summary"] = False
    if "embedder" in params:
        kwargs["embedder"] = _get_embedder()
    llm = _llm_fn()
    result = forte.run_forte(str(pdf), llm_fn=llm, out_dir=str(out_dir), **kwargs)
    if llm is None and not (result.get("meta") or {}).get("gated"):
        notes = list(result.get("rag_notes") or [])
        msg = "Explanations were not generated because no LLM API key is configured (set GEMINI_API_KEY, GROQ_API_KEY, or FORTE_LLM)."
        if msg not in notes:
            notes.append(msg)
        result["rag_notes"] = notes
    if "progress" not in params:
        progress("validating_scoring")
    return result


def retry_rag(pdf: Path, result: dict, out_dir: Path) -> dict:
    """Re-run RAG commentary and suggestions on an existing job result."""
    forte = _forte()
    llm = _llm_fn()
    if llm is None:
        raise RuntimeError("No LLM API key configured (set GEMINI_API_KEY, GROQ_API_KEY, or FORTE_LLM).")
    meta = result.get("meta") or {}
    if meta.get("gated"):
        raise RuntimeError(f"Explanations withheld: {meta['gated']}")
    if not pdf.exists():
        raise FileNotFoundError("Original PDF file is no longer on disk.")

    readable, ocr_pages = forte.ensure_readable(str(pdf), str(out_dir))
    chunks = forte.build_chunks(readable, ocr_pages=ocr_pages)
    rag = forte.RagIndex(chunks, _get_embedder())
    sp = [int(p) for v in (meta.get("statement_pages") or {}).values() for p in v]
    if sp:
        rag.set_narrative(min(sp))

    fin_int = {f: {int(k): v for k, v in d.items()} for f, d in (result.get("financials") or {}).items()}
    ratios_int = {int(k): v for k, v in (result.get("ratios") or {}).items()}
    prov = result.get("provenance") or {}
    moves = forte.detect_movements(fin_int, prov=prov)
    interpretations, rag_context = forte.explain_all(moves, rag, llm, fin=fin_int, prov=prov)
    forte._dedupe_interpretations(interpretations)
    rag_notes = [rag_context["review"]] if rag_context and rag_context.get("review") else []
    if interpretations:
        try:
            sn = forte.suggest_all(interpretations, moves, fin_int, ratios_int, result.get("classification") or {}, llm, prov)
        except Exception as e:
            sn = f"suggestions failed ({str(e)[:120]})"
        if sn:
            rag_notes.append(sn)
    result["interpretations"] = interpretations
    result["rag_context"] = rag_context
    result["rag_summary"] = forte.rag_summary(interpretations)
    result["rag_notes"] = rag_notes
    return result


def apply_manual(result: dict, field: str, year: int, value: float, absolute: bool = False) -> dict:
    """Applies a manual auditor entry and re-runs validation & ratio scoring."""
    forte = _forte()
    params = inspect.signature(forte.set_value).parameters
    kwargs: dict = {}
    if "units" in params:
        kwargs["units"] = "absolute" if absolute else "report"
    if "show" in params:
        kwargs["show"] = False
    res = forte.set_value(result, field, year, value, **kwargs)
    if isinstance(res, dict) and res.get("ok") is False:
        raise ValueError(res.get("message") or "Value failed sanity checks.")
    for name in ("revalidate", "recompute", "rescore"):
        if hasattr(forte, name):
            getattr(forte, name)(result)
            break
    return result


def benchmark(result: dict, sector: str | None, tier: str | None) -> dict:
    forte = _forte()
    xlsx_env = os.environ.get("FORTE_BENCH_XLSX")
    xlsx = Path(xlsx_env) if xlsx_env else (BACKEND_ROOT / "forte_benchmark_dataset.xlsx")
    if not xlsx.is_absolute():
        xlsx = BACKEND_ROOT / xlsx

    target = result
    if tier in ("Low", "Mid", "High"):
        target = copy.copy(result)
        cls = copy.deepcopy(result.get("classification") or {})
        cls["tier"] = tier
        bm_row = dict(cls.get("benchmark_row") or {})
        bm_row["Tier"] = tier
        if not bm_row.get("Sector") and cls.get("sector") in getattr(forte, "BENCH_SECTORS", ()):
            bm_row["Sector"] = cls.get("sector")
        cls["benchmark_row"] = bm_row
        target["classification"] = cls

    params = inspect.signature(forte.benchmark).parameters
    kwargs: dict = {}
    if "show" in params:
        kwargs["show"] = False
    if "sector" in params:
        kwargs["sector"] = sector
    raw = forte.benchmark(target, str(xlsx), **kwargs)

    # Propagate approximate Z'' flag onto the Altman Z'' metric if present
    ratios = target.get("ratios") or {}
    ys = sorted(ratios)
    if ys and isinstance(ratios[ys[-1]], dict) and ratios[ys[-1]].get("altman_approx"):
        m = (raw.get("metrics") or {}).get("Altman Z''")
        if isinstance(m, dict):
            m["approx"] = True

    return adapter.benchmark(raw, list(getattr(forte, "BENCH_SECTORS", [])))


def _forecast_bundle():
    global _FORECAST_BUNDLE, _FORECAST_BUNDLE_PATH
    model_env = os.environ.get("FORTE_FORECAST_MODEL")
    path = Path(model_env) if model_env else (BACKEND_ROOT / "forte_forecast_model.joblib")
    if not path.is_absolute():
        path = BACKEND_ROOT / path
    if not path.exists():
        raise FileNotFoundError(
            f"Forecast model not found at {path}. Train it with: python forte_forecast.py train --data \"Forecasting Dataset.xlsx\" --out forte_forecast_model.joblib"
        )
    if _FORECAST_BUNDLE is None or _FORECAST_BUNDLE_PATH != path:
        fc = importlib.import_module("forte_forecast")
        bundle = fc.load(str(path))
        for m in (bundle.get("models") or {}).values():
            if hasattr(m, "set_params"):
                m.set_params(n_jobs=1)
        for im in (bundle.get("residual_quantiles") or {}).values():
            sm = im.get("scale_model") if isinstance(im, dict) else None
            if hasattr(sm, "set_params"):
                sm.set_params(n_jobs=1)
        _FORECAST_BUNDLE = bundle
        _FORECAST_BUNDLE_PATH = path
    return _FORECAST_BUNDLE


def _scorecard_from_bundle(bundle: dict) -> list[dict]:
    metrics = bundle.get("metrics")
    if metrics is None or not len(metrics):
        return []
    # Pick the largest evaluation cohort (e.g. FY2023 -> FY2024 with ~3k-4k companies)
    best_year = int(metrics.groupby("test_year")["n"].max().idxmax())
    sub = metrics[metrics["test_year"] == best_year]
    out = []
    for _, r in sub.iterrows():
        key = str(r["item"])
        out.append({
            "key": key,
            "label": adapter.FORECAST_LABELS.get(key, key),
            "n": int(r["n"]),
            "beatsNaive": round(float(r["skill_vs_same_as_last_year"]), 2),
            "directionRight": round(float(r["direction_correct"]), 2),
            "rangeHolds": round(float(r["range_covers_truth"]), 2),
        })
    return out


def _skill_map(bundle: dict) -> dict[str, float]:
    metrics = bundle.get("metrics")
    if metrics is None or not len(metrics):
        return {}
    out: dict[str, float] = {}
    for key in metrics["item"].unique():
        sub = metrics[metrics["item"] == key].sort_values("n")
        if len(sub):
            out[str(key)] = round(float(sub["skill_vs_same_as_last_year"].iloc[-1]), 2)
    return out


def _normalize_for_forecast(result: dict) -> dict:
    """Ensure result['financials'] uses string year keys in full currency units."""
    meta = result.get("meta") or {}
    factor = adapter._fin_factor(meta)
    fin_in = result.get("financials") or {}
    fin_out = {
        field: {str(y): float(v) * factor for y, v in series.items() if adapter._num(v) is not None}
        for field, series in fin_in.items()
        if isinstance(series, dict)
    }
    cloned = dict(result)
    cloned["financials"] = fin_out
    return cloned


def forecast(result: dict) -> dict:
    fc = importlib.import_module("forte_forecast")
    meta = result.get("meta") or {}
    fy = adapter._fiscal_year(result)
    currency = meta.get("currency") or "USD"

    if meta.get("gated"):
        return adapter.forecast(
            [], fy + 1, currency, 0, [],
            f"Forecast withheld: the extracted numbers failed a hard check ({meta['gated']}). Fix the missing or flagged figures first.",
        )
    if not result.get("validation"):
        return adapter.forecast(
            [], fy + 1, currency, 0, [],
            "A forecast needs a complete set of verified statements. Fill in the missing lines on the dashboard first.",
        )

    bundle = _forecast_bundle()
    norm = _normalize_for_forecast(result)
    df = fc.forecast_from_result(norm, bundle, show_table=False)

    fin = norm.get("financials") or {}
    ta = fin.get("total_assets") or {}
    years = sorted({int(y) for d in fin.values() for y in d})
    ty = next((y for y in sorted(years, reverse=True) if str(y) in ta and str(y - 1) in ta), None)

    if df is None or not len(df) or ty is None:
        reason = "Forecast not available: need total assets for two consecutive years."
        if ty is not None and str(ty) in {str(b) for b in meta.get("blocked_years", [])}:
            reason = f"Forecast withheld: FY{ty} failed a hard check."
        elif ty is not None:
            reason = "Forecast withheld: total assets are under $1M (below the size range the model was trained on) or key figures are missing."
        return adapter.forecast([], (ty or fy) + 1, currency, int(bundle.get("trained_on") or 0), _scorecard_from_bundle(bundle), reason)

    skills = _skill_map(bundle)
    rep_col = f"FY{ty} (reported)"
    fc_col = f"FY{ty + 1} (forecast)"
    rows = []
    for _, r in df.iterrows():
        item = str(r.get("item") or "")
        key = _ITEM_TO_KEY.get(item, item.lower().replace(" ", "_"))
        hist_dict = fin.get(key) or {}
        history = sorted((int(y), float(v)) for y, v in hist_dict.items() if adapter._num(v) is not None)
        rows.append({
            "key": key,
            "last_actual": r.get(rep_col),
            "forecast": r.get(fc_col),
            "low": r.get("low (80%)"),
            "high": r.get("high (80%)"),
            "skill": skills.get(key),
            "history": history,
        })

    return adapter.forecast(
        rows,
        ty + 1,
        currency,
        int(bundle.get("trained_on") or 0),
        _scorecard_from_bundle(bundle),
    )
