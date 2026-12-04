"""FORTE API for the frontend. Run:  uvicorn forte_api.main:app --port 8000"""
from __future__ import annotations

import json
import os
import queue
import shutil
import threading
import time
import uuid
from pathlib import Path

os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
os.environ.setdefault("OMP_NUM_THREADS", "1")

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import adapter, pipeline

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = BACKEND_ROOT.parent / "forte-frontend"
DATA = Path(os.environ.get("FORTE_DATA_DIR", str(BACKEND_ROOT / "forte_data")))
MAX_MB = int(os.environ.get("FORTE_MAX_UPLOAD_MB", "60"))
ACCESS_CODE = os.environ.get("FORTE_ACCESS_CODE", "")


def _resolve_demo_dir() -> Path | None:
    if os.environ.get("FORTE_DEMO_DIR"):
        return Path(os.environ["FORTE_DEMO_DIR"])
    for candidate in (FRONTEND_DIR / "public" / "demo", FRONTEND_DIR / "dist" / "demo"):
        if (candidate / "index.json").exists():
            return candidate
    return None


DEMO_DIR = _resolve_demo_dir()
STAGE_INDEX = {"finding_pages": 1, "reading_tables": 2, "validating_scoring": 3, "reading_commentary": 4, "done": 4, "error": 0}

app = FastAPI(title="FORTE API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("FORTE_CORS", "http://localhost:5173,http://127.0.0.1:5173").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)

JOBS: dict[str, dict] = {}
QUEUE: "queue.Queue[str]" = queue.Queue()
LOCK = threading.Lock()


def _save_job_result(job: dict) -> None:
    d: Path = job["dir"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "job_meta.json").write_text(json.dumps({"name": job.get("name", "report.pdf")}), encoding="utf-8")
    res = job.get("result")
    if isinstance(res, dict):
        serializable = {k: v for k, v in res.items() if k != "figure"}
        (d / "forte_output.json").write_text(json.dumps(serializable, indent=2, default=str), encoding="utf-8")


def _worker() -> None:
    """Jobs run one at a time (the extraction stack is heavy); the frontend shows the queue position."""
    while True:
        jid = QUEUE.get()
        job = JOBS[jid]
        job.update(state="running", stage="finding_pages", started=time.time())
        try:
            def progress(stage: str) -> None:
                job["stage"] = stage
            result = pipeline.run(job["pdf"], job["dir"], progress)
            job.update(result=result, state="ready", stage="done", ended=time.time())
            _save_job_result(job)
        except Exception as e:  # shown to the user as the failure reason, never swallowed
            job.update(state="error", stage="error", error=f"{type(e).__name__}: {e}", ended=time.time())
        finally:
            QUEUE.task_done()


threading.Thread(target=_worker, daemon=True).start()


def _job(jid: str) -> dict:
    if jid not in JOBS:
        d = DATA / jid
        out_f = d / "forte_output.json"
        if out_f.exists():
            meta_f = d / "job_meta.json"
            name = "report.pdf"
            if meta_f.exists():
                try:
                    name = json.loads(meta_f.read_text(encoding="utf-8")).get("name") or name
                except Exception:
                    pass
            JOBS[jid] = {
                "id": jid,
                "state": "ready",
                "stage": "done",
                "dir": d,
                "pdf": d / "report.pdf",
                "name": name,
                "created": out_f.stat().st_mtime,
                "started": out_f.stat().st_mtime,
                "ended": out_f.stat().st_mtime,
                "result": json.loads(out_f.read_text(encoding="utf-8")),
            }
        else:
            raise HTTPException(404, "Unknown job. It may have expired; upload the PDF again.")
    return JOBS[jid]


def _ready(jid: str) -> dict:
    job = _job(jid)
    if job["state"] == "error":
        raise HTTPException(409, job.get("error") or "This job failed.")
    if job["state"] != "ready":
        raise HTTPException(409, "The report is not ready yet.")
    return job


@app.get("/api/config")
def config() -> dict:
    return {"maxUploadMb": MAX_MB, "accessCodeRequired": bool(ACCESS_CODE)}


def _demo_list() -> list[dict]:
    if not DEMO_DIR:
        return []
    idx = DEMO_DIR / "index.json"
    if not idx.exists():
        return []
    return json.loads(idx.read_text(encoding="utf-8"))


def _demo_report(jid: str) -> dict | None:
    if not DEMO_DIR:
        return None
    entry = next((d for d in _demo_list() if d.get("id") == jid), None)
    if not entry or not entry.get("file"):
        return None
    f = DEMO_DIR / entry["file"]
    if not f.exists():
        return None
    return json.loads(f.read_text(encoding="utf-8"))


@app.get("/api/demos")
def demos() -> list:
    return [d for d in _demo_list() if not d.get("hidden")]


@app.post("/api/jobs")
async def create_job(file: UploadFile = File(...), access_code: str = Form("")) -> dict:
    if ACCESS_CODE and access_code != ACCESS_CODE:
        raise HTTPException(403, "The access code is not correct.")
    jid = uuid.uuid4().hex[:12]
    d = DATA / jid
    d.mkdir(parents=True, exist_ok=True)
    pdf = d / "report.pdf"
    size = 0
    with pdf.open("wb") as out:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > MAX_MB * 1024 * 1024:
                out.close()
                shutil.rmtree(d, ignore_errors=True)
                raise HTTPException(413, f"The file is larger than {MAX_MB} MB.")
            out.write(chunk)
    if pdf.read_bytes()[:5] != b"%PDF-":
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(415, "This does not look like a PDF.")
    name = file.filename or "report.pdf"
    (d / "job_meta.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    JOBS[jid] = {"id": jid, "state": "queued", "stage": "finding_pages", "dir": d, "pdf": pdf, "name": name, "created": time.time()}
    QUEUE.put(jid)
    return {"jobId": jid}


@app.get("/api/jobs/{jid}")
def job_status(jid: str) -> dict:
    if _demo_report(jid) is not None:
        return {
            "jobId": jid,
            "state": "ready",
            "stage": "done",
            "stageIndex": 4,
            "message": "Done.",
            "elapsedSeconds": 0,
            "extractionReady": True,
            "ragStatus": "ready",
        }
    j = _job(jid)
    now = time.time()
    ahead = sum(1 for o in JOBS.values() if o["state"] == "queued" and o["created"] < j["created"]) + sum(
        1 for o in JOBS.values() if o["state"] == "running" and o is not j
    )
    ready = j["state"] == "ready"
    return {
        "jobId": jid,
        "state": j["state"],
        "stage": j["stage"],
        "stageIndex": STAGE_INDEX.get(j["stage"], 1),
        "message": {
            "queued": "Waiting for earlier jobs to finish.",
            "running": "Working through the report.",
            "ready": "Done.",
            "error": j.get("error", "Failed."),
        }[j["state"]],
        "elapsedSeconds": int((j.get("ended") or now) - (j.get("started") or j["created"])) if j["state"] != "queued" else 0,
        "extractionReady": ready,
        "ragStatus": "ready" if ready else ("pending" if j["state"] != "error" else "unavailable"),
        **({"queuePosition": ahead + 1} if j["state"] == "queued" else {}),
        **({"error": j["error"]} if j["state"] == "error" else {}),
    }


def _pages(job: dict) -> list[int]:
    res = job.get("result") or {}
    pages: set[int] = set()
    for m in res.get("interpretations") or []:
        if m.get("page"):
            pages.add(int(m["page"]))
        for q in (m.get("quotes") or m.get("supporting_quotes") or []):
            if isinstance(q, dict) and q.get("page"):
                pages.add(int(q["page"]))
    for f in (res.get("provenance") or {}).values():
        if not isinstance(f, dict):
            continue
        if f.get("page"):
            pages.add(int(f["page"]))
        for p in f.values():
            if isinstance(p, dict) and p.get("page"):
                pages.add(int(p["page"]))
    return sorted(pages)


@app.get("/api/jobs/{jid}/report")
def get_report(jid: str) -> dict:
    demo = _demo_report(jid)
    if demo is not None:
        return demo
    j = _ready(jid)
    return adapter.report(j["result"], jid, j["name"], _pages(j))


class Manual(BaseModel):
    field: str
    year: str  # 'current' | 'prior'
    value: float
    units: str


@app.post("/api/jobs/{jid}/manual")
def manual(jid: str, body: Manual) -> dict:
    demo = _demo_report(jid)
    if demo is not None:
        return {"checks": demo["checks"], "zscore": demo["zscore"], "missingFields": []}
    j = _ready(jid)
    meta = j["result"].get("meta") or {}
    fy = adapter._fiscal_year(j["result"])
    year = fy if body.year == "current" else fy - 1
    typed_full = body.value * adapter.UNIT_FACTOR.get(body.units, 1)
    if "unit" in meta:
        val = typed_full / adapter.UNIT_FACTOR[adapter._unit(meta)]
        absolute = False
    else:
        val = typed_full
        absolute = True
    try:
        j["result"] = pipeline.apply_manual(j["result"], body.field, year, val, absolute=absolute)
        _save_job_result(j)
    except Exception as e:
        raise HTTPException(422, f"The value could not be applied: {e}")
    r = adapter.report(j["result"], jid, j["name"], _pages(j))
    return {"checks": r["checks"], "zscore": r["zscore"], "missingFields": r["missingFields"]}


@app.get("/api/jobs/{jid}/benchmark")
def get_benchmark(jid: str, sector: str | None = None, tier: str | None = None) -> dict:
    demo = _demo_report(jid)
    if demo is not None:
        b = demo.get("benchmark") or {}
        if not b:
            return {
                "sector": demo["company"]["sector"],
                "tier": demo["company"]["tier"],
                "basis": "",
                "peerCount": 0,
                "peerNames": [],
                "adjacentPeers": [],
                "sectorPeers": 0,
                "availableSectors": [],
                "warnings": [],
                "caveat": None,
                "metrics": [],
                "message": "No benchmark is available for this demo report.",
            }
        s = sector or b.get("sector")
        t = tier or b.get("tier")
        if s == b.get("sector") and t == b.get("tier"):
            return b
        return {
            **b,
            "sector": s,
            "tier": t,
            "basis": "",
            "peerCount": 0,
            "peerNames": [],
            "adjacentPeers": [],
            "sectorPeers": 0,
            "metrics": [],
            "caveat": None,
            "message": "Demo report only includes precomputed peers for its own sector and tier. Upload a PDF to compare across other sectors or tiers.",
        }

    j = _ready(jid)
    if tier not in (None, "Low", "Mid", "High"):
        raise HTTPException(422, "tier must be Low, Mid or High.")
    try:
        return pipeline.benchmark(j["result"], sector, tier)
    except Exception as e:
        raise HTTPException(500, f"Benchmark failed: {e}")


@app.get("/api/jobs/{jid}/forecast")
def get_forecast(jid: str) -> dict:
    demo = _demo_report(jid)
    if demo is not None:
        return demo.get("forecast") or {
            "forYear": 0,
            "currency": demo["company"]["currency"],
            "withheldReason": "No forecast is available for this demo report.",
            "rows": [],
            "scorecard": [],
            "trainedOn": 0,
            "methodNote": "",
        }
    j = _ready(jid)
    try:
        return pipeline.forecast(j["result"])
    except Exception as e:
        raise HTTPException(500, f"Forecast failed: {e}")


@app.post("/api/jobs/{jid}/rag/retry")
def rag_retry(jid: str) -> dict:
    if _demo_report(jid) is not None:
        return {"ok": True}
    j = _ready(jid)
    try:
        with LOCK:
            j["result"] = pipeline.retry_rag(j["pdf"], j["result"], j["dir"])
            _save_job_result(j)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, f"RAG retry failed: {type(e).__name__}: {e}")
    return {"ok": True}


@app.get("/api/jobs/{jid}/page/{n}.png")
def page_png(jid: str, n: int) -> Response:
    if _demo_report(jid) is not None and DEMO_DIR:
        for p in (DEMO_DIR / "pages" / "datadog" / f"p{n}.png", DEMO_DIR / "pages" / jid / f"p{n}.png"):
            if p.exists():
                return FileResponse(p, media_type="image/png")
        raise HTTPException(404, "Page image unavailable in demo.")

    j = _job(jid)
    out = j["dir"] / "pages" / f"p{n}.png"
    if not out.exists():
        try:
            import fitz  # PyMuPDF
            doc = fitz.open(j["pdf"])
            if not 1 <= n <= doc.page_count:
                raise HTTPException(404, "No such page.")
            out.parent.mkdir(exist_ok=True)
            page = doc[n - 1]  # 1-based PDF page numbers
            page.get_pixmap(matrix=fitz.Matrix(723 / page.rect.width, 723 / page.rect.width)).save(out)
        except ImportError:
            raise HTTPException(501, "PyMuPDF is not installed.")
    return FileResponse(out, media_type="image/png")


_DIST = FRONTEND_DIR / "dist"
if (_DIST / "index.html").exists():
    app.mount("/", StaticFiles(directory=str(_DIST), html=True), name="frontend")
