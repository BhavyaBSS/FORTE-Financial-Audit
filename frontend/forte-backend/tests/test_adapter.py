"""Synthetic fixture: invented numbers used ONLY to exercise the converter. Never shipped as data."""
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from forte_api import adapter, main, pipeline

FY = 2025
RESULT = {
    "meta": {"company_name": "Test Co", "fiscal_year": FY, "unit": "thousands", "currency": "USD", "basis": "consolidated"},
    "financials": {
        "total_assets": {FY: 1000, FY - 1: 800}, "total_equity": {FY: 600, FY - 1: 500}, "total_liabilities": {FY: 400, FY - 1: 300},
        "revenue": {FY: 500, FY - 1: 400, FY - 2: 300}, "operating_income": {FY: -10, FY - 1: 20},
    },
    "field_status": {"total_assets": {FY: "check"}},
    "provenance": {"revenue": {FY: {"method": "vote", "page": 5, "label": "Revenue"}}, "total_assets": {FY: {"method": "model", "page": 4, "label": "Total assets"}}},
    "gaps": ["retained_earnings"],
    "validation": {"checks": [{"year": FY, "name": "assets = liabilities + equity", "passed": True, "detail": "ok"}, {"year": FY, "name": "x", "passed": False, "detail": "bad"}]},
    "ratios": {"zscore": {}},
    "interpretations": [
        {"metric": "revenue", "label": "Revenue", "from_year": FY - 1, "to_year": FY, "prior": 400, "current": 500, "status": "verified", "explanation": "Up.",
         "quotes": [{"text": "Revenue rose.", "page": 5, "section": "MD&A", "verified": True, "role": "cause"}]},
        {"metric": "operating_income", "from_year": FY - 1, "to_year": FY, "prior": 20, "current": -10, "status": "unverified", "explanation": "should be hidden", "quotes": []},
    ],
    "rag_notes": ["note"],
}


def test_money_is_full_units_and_gaps_are_missing():
    r = adapter.report(RESULT, "j1", "x.pdf")
    bs = {l["key"]: l for l in r["statements"]["balanceSheet"]}
    assert bs["total_assets"]["current"] == 1_000_000 and bs["total_assets"]["prior"] == 800_000
    assert bs["total_assets"]["status"] == "check" and bs["total_assets"]["origin"] == "model_read"
    assert bs["retained_earnings"]["current"] is None and bs["retained_earnings"]["status"] == "missing"
    assert [m["field"] for m in r["missingFields"]] == ["retained_earnings"]


def test_zscore_withheld_not_invented():
    z = adapter.report(RESULT, "j1", "x.pdf")["zscore"]
    assert z["value"] is None and z["zone"] is None and "retained earnings" in z["withheldReason"]


def test_unverified_explanation_hidden_and_swing():
    mv = {m["metric"]: m for m in adapter.report(RESULT, "j1", "x.pdf")["rag"]["movements"]}
    assert mv["revenue"]["explanation"] == "Up." and mv["revenue"]["quotes"][0]["verification"] == "verified"
    assert mv["operating_income"]["explanation"] is None and mv["operating_income"]["swing"] == "profit to loss"


def test_checks_counted():
    c = adapter.report(RESULT, "j1", "x.pdf")["checks"]
    assert (c["passed"], c["total"]) == (1, 2)


def test_benchmark_reliability_and_empty_message():
    b = adapter.benchmark({"sector": "S", "tier": "Mid", "peers": list("abcdefgh"), "metrics": {"growth": {"company": .1, "median": .05, "min": 0, "max": .2, "position": "above", "rank": "1 of 9"}}}, ["S"])
    assert b["metrics"][0]["reliability"] == "reasonable" and b["message"] is None
    assert adapter.benchmark({"sector": "S", "tier": "Mid", "peers": []}, ["S"])["message"]


def test_forecast_derived_has_no_range():
    f = adapter.forecast([{"key": "total_liabilities", "last_actual": 1, "forecast": 2, "low": 0, "high": 3, "skill": .5, "history": [(2025, 1)]}], 2026, "USD", 10, [])
    assert f["rows"][0]["derived"] and f["rows"][0]["low"] is None and f["rows"][0]["skillVsLastYear"] is None


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "DATA", tmp_path)
    monkeypatch.setattr(pipeline, "run", lambda pdf, out, progress: (progress("reading_tables"), RESULT)[1])
    return TestClient(main.app)


def test_job_flow_and_upload_rules(client):
    assert client.get("/api/config").json() == {"maxUploadMb": 60, "accessCodeRequired": False}
    assert client.post("/api/jobs", files={"file": ("a.pdf", b"not a pdf")}).status_code == 415
    jid = client.post("/api/jobs", files={"file": ("a.pdf", b"%PDF-1.4 x")}).json()["jobId"]
    for _ in range(50):
        s = client.get(f"/api/jobs/{jid}").json()
        if s["state"] == "ready":
            break
        time.sleep(0.05)
    assert s["extractionReady"] and s["ragStatus"] == "ready"
    rep = client.get(f"/api/jobs/{jid}/report").json()
    assert rep["company"]["name"] == "Test Co" and rep["sourceFile"] == "a.pdf"
    assert client.get("/api/jobs/nope").status_code == 404


def test_real_forte_result_shape_and_pipeline_benchmark_forecast():
    real_like = {
        "meta": {"company": "Real Co", "currency": "USD", "scale": 1e3, "basis": "consolidated", "gated": None, "blocked_years": []},
        "financials": {
            "cash": {"2025": 400_000_000, "2024": 300_000_000},
            "total_current_assets": {"2025": 1_200_000_000, "2024": 1_000_000_000},
            "total_assets": {"2025": 2_000_000_000, "2024": 1_800_000_000},
            "total_current_liabilities": {"2025": 500_000_000, "2024": 450_000_000},
            "total_liabilities": {"2025": 900_000_000, "2024": 850_000_000},
            "total_liabilities_and_equity": {"2025": 2_000_000_000, "2024": 1_800_000_000},
            "total_equity": {"2025": 1_100_000_000, "2024": 950_000_000},
            "retained_earnings": {"2025": 200_000_000, "2024": 150_000_000},
            "revenue": {"2025": 1_500_000_000, "2024": 1_200_000_000},
            "cogs": {"2025": 400_000_000, "2024": 350_000_000},
            "gross_profit": {"2025": 1_100_000_000, "2024": 850_000_000},
            "operating_income": {"2025": 150_000_000, "2024": 100_000_000},
            "net_income": {"2025": 120_000_000, "2024": 80_000_000},
        },
        "field_status": {"total_assets": {"2025": "ok", "2024": "ok"}},
        "provenance": {"total_assets": {"label": "Total assets", "page": 12, "method": "camelot_lattice", "scale": 1000, "also_found_by": ["pdfplumber_table"]}},
        "gaps": [{"field": "interest_expense", "year": "2025", "how": "missing", "detail": "not found"}],
        "validation": [{"year": 2025, "check": "assets = total liabilities + total equity", "passed": True, "detail": "ok"},
                       {"year": "all", "check": "same basis", "passed": True, "detail": "ok"}],
        "ratios": {"2025": {"altman_z2": 4.5, "altman_zone": "Safe", "gross_margin": 0.7333, "net_margin": 0.08, "roa": 0.06, "current_ratio": 2.4, "liabilities_to_equity": 0.8182}},
        "interpretations": [
            {"metric": "revenue", "label": "Revenue", "prior_year": 2024, "current_year": 2025,
             "figures": {"prior": 1_200_000_000, "current": 1_500_000_000, "delta": 300_000_000},
             "status": "verified", "explanation": "Revenue grew.",
             "supporting_quotes": [{"quote": "Revenue grew 25%.", "page": 5, "section": "MD&A", "verification": "verified"}],
             "judge": {"roles": ["cause"], "explanation_supported": True, "issue": None}},
        ],
        "rag_summary": {"movements": 1, "explained_by_report": 1},
        "classification": {"company_name": "Real Co", "sector": "Tech/SaaS", "industry": "Software", "sector_confidence": 0.9,
                           "tier": "High", "tier_basis": "test", "revenue_usd": 1_500_000_000, "fiscal_year": 2025,
                           "benchmark_row": {"Sector": "Tech/SaaS", "Tier": "High", "Company Name": "Real Co"}},
    }
    rep = adapter.report(real_like, "j2", "real.pdf", [5, 12])
    assert rep["company"]["name"] == "Real Co" and rep["company"]["unit"] == "thousands" and rep["company"]["fiscalYear"] == 2025
    bs = {l["key"]: l for l in rep["statements"]["balanceSheet"]}
    assert bs["total_assets"]["current"] == 2_000_000_000 and bs["total_assets"]["page"] == 12
    assert rep["checks"]["passed"] == 2 and rep["checks"]["items"][1]["year"] is None
    assert rep["zscore"]["value"] == 4.5 and rep["zscore"]["zone"] == "safe" and len(rep["zscore"]["components"]) == 4
    assert rep["rag"]["explained"] == 1 and rep["rag"]["movements"][0]["quotes"][0]["role"] == "cause"
    bm = pipeline.benchmark(real_like, "Tech/SaaS", "High")
    assert bm["peerCount"] > 0 and len(bm["metrics"]) >= 6
    fc = pipeline.forecast(real_like)
    assert fc["withheldReason"] is None and fc["forYear"] == 2026 and len(fc["rows"]) == 6 and len(fc["scorecard"]) == 5


def test_embedder_falls_back_to_gemini_when_sentence_transformers_missing(monkeypatch):
    import builtins
    import sys
    import types as py_types
    import numpy as np
    import forte

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "sentence_transformers":
            raise ModuleNotFoundError("No module named 'sentence_transformers'")
        return real_import(name, *args, **kwargs)

    class FakeModels:
        def embed_content(self, *, model, contents, config=None):
            embs = [py_types.SimpleNamespace(values=[3.0, 4.0]) for _ in contents]
            return py_types.SimpleNamespace(embeddings=embs)

    class FakeClient:
        def __init__(self, api_key):
            self.api_key = api_key
            self.models = FakeModels()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(builtins, "__import__", fake_import)
    from google import genai
    monkeypatch.setattr(genai, "Client", FakeClient)

    emb = forte.Embedder()
    assert emb.backend == "gemini"
    docs = emb.encode_docs(["revenue grew", "debt fell"])
    assert docs.shape == (2, 2) and np.allclose(np.linalg.norm(docs, axis=1), 1.0)
    q = emb.encode_query("why did revenue grow?")
    assert q.shape == (2,) and np.isclose(np.linalg.norm(q), 1.0)


def test_rag_index_falls_back_to_bm25_on_429_quota_error():
    import forte

    class QuotaEmbedder:
        def encode_docs(self, texts):
            raise RuntimeError("429 RESOURCE_EXHAUSTED: Embed content requests per minute limit exceeded")

    chunks = [forte.Chunk(0, "Revenue grew 20% due to cloud expansion.", "MD&A", "mdna", 1, 1)]
    rag = forte.RagIndex(chunks, QuotaEmbedder())
    assert rag.index is None
    assert "quota exceeded" in rag.embed_error.lower()
    hits = rag.search("why did revenue grow", k=1)
    assert len(hits) == 1 and hits[0][0].text.startswith("Revenue grew")


def test_embedder_retries_on_429_and_succeeds(monkeypatch):
    import builtins
    import time
    import types as py_types
    import forte

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "sentence_transformers":
            raise ModuleNotFoundError("No module named 'sentence_transformers'")
        return real_import(name, *args, **kwargs)

    calls = {"n": 0}
    sleeps = []

    class FakeModels:
        def embed_content(self, *, model, contents, config=None):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("429 RESOURCE_EXHAUSTED: Please retry in 12.5s.")
            return py_types.SimpleNamespace(embeddings=[py_types.SimpleNamespace(values=[1.0, 0.0]) for _ in contents])

    class FakeClient:
        def __init__(self, api_key):
            self.models = FakeModels()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    from google import genai
    monkeypatch.setattr(genai, "Client", FakeClient)

    emb = forte.Embedder()
    vecs = emb.encode_docs([f"chunk {i}" for i in range(95)])
    assert vecs.shape == (95, 2)
    assert calls["n"] == 3 and sleeps == [14.5]
