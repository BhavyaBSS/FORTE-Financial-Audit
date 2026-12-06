"""
Converts FORTE pipeline output into the JSON the frontend expects (src/types/report.ts).

Pure functions, no I/O, no FastAPI: easy to test with a plain dict.

Supports both real forte.py (v7.11) `run_forte()` dicts and the synthetic fixture in `tests/test_adapter.py`.
"""
from __future__ import annotations

import math
from typing import Any, Iterable

UNIT_FACTOR = {"units": 1, "thousands": 1e3, "millions": 1e6, "billions": 1e9, "crores": 1e7, "lakhs": 1e5}
_SCALE_TO_UNIT = {1: "units", 1000: "thousands", 100000: "lakhs", 1000000: "millions", 10000000: "crores", 1000000000: "billions"}

BALANCE = [
    ("cash", "Cash and cash equivalents"),
    ("total_current_assets", "Total current assets"),
    ("total_assets", "Total assets"),
    ("total_current_liabilities", "Total current liabilities"),
    ("total_liabilities", "Total liabilities"),
    ("total_liabilities_and_equity", "Total liabilities and equity"),
    ("total_equity", "Total stockholders' equity"),
    ("retained_earnings", "Retained earnings"),
]
INCOME = [
    ("revenue", "Revenue"),
    ("cogs", "Cost of revenue"),
    ("gross_profit", "Gross profit"),
    ("research_development", "Research and development"),
    ("sales_marketing", "Sales and marketing"),
    ("general_admin", "General and administrative"),
    ("operating_income", "Operating income (loss)"),
    ("interest_expense", "Interest expense"),
    ("pretax_income", "Income before income taxes"),
    ("net_income", "Net income"),
]
WHY_NEEDED = {
    "retained_earnings": "Needed for the Altman Z″: X2 = retained earnings / total assets.",
    "total_current_assets": "Needed for the Altman Z″: X1 = working capital / total assets.",
    "total_current_liabilities": "Needed for the Altman Z″: X1 = working capital / total assets.",
    "total_assets": "Needed for every ratio and for the Altman Z″.",
    "total_liabilities": "Needed for the Altman Z″: X4 = equity / total liabilities.",
    "total_equity": "Needed for the Altman Z″: X4 = equity / total liabilities.",
    "operating_income": "Needed for the Altman Z″: X3 = EBIT / total assets.",
}
METHOD_TO_ORIGIN = {
    "vote": "parser_vote",
    "camelot_lattice": "parser_vote",
    "camelot_stream": "parser_vote",
    "pdfplumber_table": "parser_vote",
    "pymupdf_lines": "parser_vote",
    "text_lines": "parser_vote",
    "pymupdf_columns": "parser_vote",
    "text_columns": "parser_vote",
    "identity": "identity",
    "derived": "identity",
    "single": "single_candidate",
    "candidate": "single_candidate",
    "gap-candidate": "single_candidate",
    "model": "model_read",
    "llm-read": "model_read",
    "gap-llm": "model_read",
    "approx-ebit": "model_read",
    "proxy-other-equity": "model_read",
    "manual": "auditor_entry",
}
STATUSES = {"verified", "partial", "indirect", "unverified", "insufficient_evidence", "llm_error"}
ZONES = {"safe", "grey", "distress"}
Z_INPUT_LABELS = (
    ("Current assets", "total_current_assets"),
    ("Current liabilities", "total_current_liabilities"),
    ("Total assets", "total_assets"),
    ("Retained earnings", "retained_earnings"),
    ("Operating income (EBIT)", "operating_income"),
    ("Total equity", "total_equity"),
    ("Total liabilities", "total_liabilities"),
)


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def _at(d: Any, year: int) -> Any:
    """d[year] where the key may be an int or a string."""
    if not isinstance(d, dict):
        return None
    return d.get(year, d.get(str(year)))


def _full(v: Any, factor: float) -> float | None:
    f = _num(v)
    return None if f is None else f * factor


def _change(cur: float | None, pri: float | None) -> float | None:
    if cur is None or pri is None or pri == 0:
        return None
    return (cur - pri) / abs(pri)


def _unit(meta: dict) -> str:
    if meta.get("unit"):
        u = str(meta.get("unit")).lower()
        return u if u in UNIT_FACTOR else "units"
    sc = _num(meta.get("scale"))
    if sc is not None:
        return _SCALE_TO_UNIT.get(int(round(sc)), "units")
    return "units"


def _fin_factor(meta: dict) -> float:
    """Synthetic fixtures put reported-unit values with meta['unit']; real forte.py already stores absolute units and sets meta['scale']."""
    if "unit" in meta:
        return UNIT_FACTOR[_unit(meta)]
    return 1.0


def _fiscal_year(result: dict) -> int:
    meta = result.get("meta") or {}
    cls = result.get("classification") or {}
    fy = meta.get("fiscal_year") or meta.get("fiscalYear") or cls.get("fiscal_year")
    if fy:
        return int(fy)
    years = []
    for series in (result.get("financials") or {}).values():
        if isinstance(series, dict):
            for y in series:
                try:
                    years.append(int(y))
                except (TypeError, ValueError):
                    pass
    return max(years) if years else 0


def _prov_for(prov: dict, key: str, fy: int) -> dict:
    entry = prov.get(key)
    if not isinstance(entry, dict):
        return {}
    by_year = _at(entry, fy)
    if isinstance(by_year, dict):
        return by_year
    # forte.py stores provenance[field] as a flat dict {label, page, method, scale, ...}
    if any(k in entry for k in ("page", "label", "method", "also_found_by")):
        return entry
    return {}


def _origin(p: dict, raw_status: str) -> str:
    if raw_status == "manual":
        return "auditor_entry"
    method = str(p.get("method") or "")
    if method in METHOD_TO_ORIGIN:
        return METHOD_TO_ORIGIN[method]
    if p.get("also_found_by"):
        return "parser_vote"
    return "parser_vote"


def company(result: dict) -> dict:
    meta, cls = result.get("meta") or {}, result.get("classification") or {}
    fy = _fiscal_year(result)
    conf = cls.get("confidence") if cls.get("confidence") is not None else cls.get("sector_confidence")
    tier = cls.get("tier") or meta.get("tier")
    if tier not in ("Low", "Mid", "High"):
        tier = "Mid"
    return {
        "name": meta.get("company_name") or meta.get("company") or cls.get("company_name") or "Unnamed company",
        "sector": cls.get("sector") or meta.get("sector") or "Unknown",
        "industry": cls.get("industry"),
        "sectorConfidence": _num(conf) or 0.0,
        "needsSectorConfirmation": bool(cls.get("needs_confirmation") or cls.get("needs_sector_confirmation") or result.get("needs_sector_confirmation")),
        "tier": tier,
        "tierBasis": cls.get("tier_basis") or "Low < $70M <= Mid < $750M <= High",
        "revenueUsd": _num(cls.get("revenue_usd")),
        "currency": meta.get("currency") or "USD",
        "unit": _unit(meta),
        "basis": "standalone" if str(meta.get("basis", "")).lower().startswith("stand") else "consolidated",
        "fiscalYear": fy,
        "priorYear": fy - 1 if fy else 0,
        "notes": [str(n) for n in (meta.get("notes") or cls.get("notes") or [])],
    }


def lines(result: dict, table: list[tuple[str, str]]) -> list[dict]:
    meta = result.get("meta") or {}
    factor = _fin_factor(meta)
    fy = _fiscal_year(result)
    fin, st, prov = result.get("financials") or {}, result.get("field_status") or {}, result.get("provenance") or {}
    out = []
    for key, label in table:
        series = fin.get(key) or {}
        cur, pri, old = (_full(_at(series, fy - i), factor) for i in range(3))
        p = _prov_for(prov, key, fy)
        raw = str(_at(st.get(key) or {}, fy) or "")
        status = "missing" if cur is None else ("check" if raw == "check" else "ok")
        page = p.get("page")
        out.append({
            "key": key,
            "label": label,
            "current": cur,
            "prior": pri,
            "older": old,
            "changePct": _change(cur, pri),
            "page": int(page) if page is not None else None,
            "sourceLabel": p.get("label"),
            "status": status,
            "origin": _origin(p, raw),
        })
    return out


def missing_fields(result: dict) -> list[dict]:
    names = dict(BALANCE + INCOME)
    seen: set[str] = set()
    out: list[dict] = []
    for g in result.get("gaps") or []:
        if isinstance(g, str):
            f = g
        elif isinstance(g, dict):
            if g.get("how") != "missing":
                continue
            f = str(g.get("field") or "")
        else:
            continue
        if f in names and f not in seen:
            seen.add(f)
            out.append({
                "field": f,
                "label": names[f],
                "whyNeeded": WHY_NEEDED.get(f, "Needed for the checks and ratios."),
            })
    return out


def checks(result: dict) -> dict:
    raw_val = result.get("validation")
    if isinstance(raw_val, dict):
        raw_items = raw_val.get("checks") or []
    elif isinstance(raw_val, list):
        raw_items = raw_val
    else:
        raw_items = []
    items = []
    for c in raw_items:
        if not isinstance(c, dict):
            continue
        yr = c.get("year")
        year = None if yr in (None, "all", "") else int(yr)
        items.append({
            "year": year,
            "name": str(c.get("name") or c.get("check") or ""),
            "passed": bool(c.get("passed")),
            "detail": str(c.get("detail") or ""),
        })
    return {"passed": sum(1 for i in items if i["passed"]), "total": len(items), "items": items}


def _z_components_from_fin(result: dict, fy: int) -> list[dict]:
    fin = result.get("financials") or {}
    g = lambda f: _num(_at(fin.get(f) or {}, fy))
    tca, tcl, ta = g("total_current_assets"), g("total_current_liabilities"), g("total_assets")
    re_, ebit, te, tl = g("retained_earnings"), g("operating_income"), g("total_equity"), g("total_liabilities")
    if None in (tca, tcl, ta, re_, ebit, te, tl) or ta == 0 or tl == 0:
        return []
    raw = [
        ("x1", "Working capital / total assets", (tca - tcl) / ta, 6.56),
        ("x2", "Retained earnings / total assets", re_ / ta, 3.26),
        ("x3", "EBIT / total assets", ebit / ta, 6.72),
        ("x4", "Equity / total liabilities", te / tl, 1.05),
    ]
    return [
        {"key": k, "label": label, "value": round(v, 4), "weight": w, "contribution": round(v * w, 3)}
        for k, label, v, w in raw
    ]


def zscore(result: dict) -> dict:
    meta = result.get("meta") or {}
    fy = _fiscal_year(result)
    ratios = result.get("ratios") or {}
    weights = {
        "x1": ("Working capital / total assets", 6.56),
        "x2": ("Retained earnings / total assets", 3.26),
        "x3": ("EBIT / total assets", 6.72),
        "x4": ("Equity / total liabilities", 1.05),
    }

    if "zscore" in ratios and isinstance(ratios.get("zscore"), dict):
        z = ratios["zscore"]
        cur, pri = _at(z, fy) or {}, _at(z, fy - 1) or {}
        withheld = ratios.get("withheld_reason") or (
            result.get("validation").get("withheld_reason") if isinstance(result.get("validation"), dict) else None
        )
        value = _num(cur.get("z"))
        if value is None and not withheld:
            gaps = result.get("gaps") or []
            gap_names = [g["field"] if isinstance(g, dict) else str(g) for g in gaps]
            withheld = (
                f"Z″ cannot be computed: {', '.join(g.replace('_', ' ') for g in gap_names)} not found in the extracted statements."
                if gap_names else "Z″ was not computed."
            )
        comps = []
        if value is not None:
            for k, (label, w) in weights.items():
                v = _num(cur.get(k))
                if v is not None:
                    comps.append({"key": k, "label": label, "value": round(v, 4), "weight": w, "contribution": round(v * w, 3)})
        zone = cur.get("zone") if cur.get("zone") in ZONES else None
        pzone = pri.get("zone") if pri.get("zone") in ZONES else None
        pval = _num(pri.get("z"))
        return {
            "value": None if value is None else round(value, 2),
            "zone": zone if value is not None else None,
            "priorValue": None if pval is None else round(pval, 2),
            "priorZone": pzone,
            "components": comps,
            "approximations": [str(a) for a in (cur.get("approximations") or [])],
            "withheldReason": None if value is not None else withheld,
            "notApplicableReason": result.get("z_not_applicable_reason"),
        }

    # Real forte.py format: ratios = {"2025": {"altman_z2": ..., "altman_zone": "Safe", ...}}
    cur = _at(ratios, fy) or {}
    pri = _at(ratios, fy - 1) or {}
    value = _num(cur.get("altman_z2"))
    pval = _num(pri.get("altman_z2"))
    zone_str = str(cur.get("altman_zone") or "").lower()
    pzone_str = str(pri.get("altman_zone") or "").lower()
    zone = zone_str if zone_str in ZONES else None
    pzone = pzone_str if pzone_str in ZONES else None
    comps = _z_components_from_fin(result, fy) if value is not None else []
    approx_raw = cur.get("altman_approx")
    if isinstance(approx_raw, list):
        approximations = [str(a) for a in approx_raw]
    elif isinstance(approx_raw, str) and approx_raw.strip():
        approximations = [s.strip() for s in approx_raw.split(";") if s.strip()]
    else:
        approximations = []

    not_app = result.get("z_not_applicable_reason")
    if not not_app:
        for g in result.get("gaps") or []:
            if isinstance(g, dict) and g.get("how") == "not applicable":
                not_app = g.get("detail")
                break

    withheld = None
    if value is None:
        if meta.get("gated"):
            withheld = f"Z″ withheld because extracted figures failed a hard check ({meta['gated']})."
        elif not_app:
            withheld = not_app
        else:
            fin = result.get("financials") or {}
            miss = [label.lower() for label, f in Z_INPUT_LABELS if _num(_at(fin.get(f) or {}, fy)) is None]
            withheld = (
                f"Z″ cannot be computed: {', '.join(miss)} not found in the extracted statements."
                if miss else "Z″ was not computed."
            )

    return {
        "value": None if value is None else round(value, 2),
        "zone": zone if value is not None else None,
        "priorValue": None if pval is None else round(pval, 2),
        "priorZone": pzone if pval is not None else None,
        "components": comps,
        "approximations": approximations,
        "withheldReason": None if value is not None else withheld,
        "notApplicableReason": not_app,
    }


def _quote(q: dict, judge_role: str | None = None) -> dict:
    verified = bool(q.get("verified", True))
    role = q.get("role") or judge_role or ""
    role = role if role in {"cause", "context", "unrelated"} else "context"
    ver_raw = q.get("verification")
    if ver_raw in {"verified", "verified-auto-cited"}:
        verification = ver_raw
    else:
        verification = "verified" if verified and not q.get("auto_cited") else "verified-auto-cited"
    return {
        "text": str(q.get("text") if q.get("text") is not None else (q.get("quote") or "")),
        "page": int(q.get("page") or 0),
        "section": str(q.get("section") or ""),
        "role": role,
        "verification": verification,
    }


def _movement_flags(m: dict) -> list[str]:
    flags = [str(f) for f in (m.get("flags") or [])]
    if flags:
        return flags
    if m.get("retried"):
        flags.append("Retried once by the verifier.")
    loose = m.get("loose_wording") or []
    if loose:
        quoted = ", ".join(f'"{w}"' for w in loose)
        flags.append(f"Wording not found in the quotes: {quoted} - check against the report.")
    same = m.get("same_evidence_as") or []
    if same:
        flags.append(f"Uses the same cited passages as {', '.join(str(s) for s in same)}.")
    return flags


def rag(result: dict, status: str = "ready") -> dict:
    if status != "ready":
        return {"status": status, "explained": 0, "total": 0, "movements": [], "suggestions": [], "notes": []}
    moves = []
    extra_suggestions = []
    for m in result.get("interpretations") or []:
        figs = m.get("figures") or {}
        cur = _num(m.get("current") if m.get("current") is not None else figs.get("current"))
        pri = _num(m.get("prior") if m.get("prior") is not None else figs.get("prior"))
        if cur is None or pri is None:
            continue
        st = m.get("status") if m.get("status") in STATUSES else "unverified"
        if m.get("status") == "no_llm":
            st = "llm_error"
        bridge_by_label = {str(b.get("label")): b for b in (m.get("bridge") or []) if isinstance(b, dict)}
        comps = []
        for c in (m.get("components") or []):
            if not isinstance(c, dict):
                continue
            b = bridge_by_label.get(str(c.get("label")), {})
            c_pri = _num(c.get("prior") if c.get("prior") is not None else b.get("prior"))
            c_cur = _num(c.get("current") if c.get("current") is not None else b.get("current"))
            comps.append({
                "label": c.get("label"),
                "prior": c_pri,
                "current": c_cur,
                "changePct": _change(c_cur, c_pri),
                "status": c.get("status") if c.get("status") in STATUSES else "unverified",
            })

        raw_quotes = m.get("quotes") if m.get("quotes") is not None else (m.get("supporting_quotes") or [])
        judge_roles = (m.get("judge") or {}).get("roles") or []
        quotes = [_quote(q, judge_roles[i] if i < len(judge_roles) else None) for i, q in enumerate(raw_quotes)]

        shown = st in {"verified", "partial", "indirect"}
        from_yr = int(m.get("from_year") or m.get("prior_year") or 0)
        to_yr = int(m.get("to_year") or m.get("current_year") or 0)
        delta = _num(figs.get("delta"))
        model_note = m.get("model_note") or (m.get("judge") or {}).get("issue")
        moves.append({
            "metric": m.get("metric"),
            "label": m.get("label") or str(m.get("metric", "")).replace("_", " ").title(),
            "fromYear": from_yr,
            "toYear": to_yr,
            "prior": pri,
            "current": cur,
            "delta": delta if delta is not None else (cur - pri),
            "changePct": _change(cur, pri),
            "swing": m.get("swing") or (("profit to loss" if pri > 0 > cur else "loss to profit") if pri * cur < 0 else None),
            "status": st,
            "explanation": (m.get("explanation") or None) if shown else None,
            "quotes": quotes,
            "unexplainedPart": m.get("unexplained") or m.get("unexplained_part") or None,
            "viaComponents": bool(m.get("via_components") or comps),
            **({"components": comps} if comps else {}),
            "flags": _movement_flags(m),
            **({"modelNote": str(model_note)} if model_note else {}),
        })

        sg = m.get("suggestion") or {}
        for h in sg.get("hypotheses") or []:
            txt = str(h.get("text") or "").strip()
            if txt:
                extra_suggestions.append({"metric": m.get("metric"), "text": txt})

    summ = result.get("rag_summary") or {}
    explained = int(
        summ.get(
            "explained",
            summ.get("explained_by_report", sum(1 for mv in moves if mv["status"] in {"verified", "partial"})),
        )
    )
    total = int(summ.get("total", summ.get("movements", len(moves))))
    top_suggestions = [{"metric": s.get("metric"), "text": str(s.get("text", ""))} for s in (result.get("suggestions") or [])]
    return {
        "status": "ready",
        "explained": explained,
        "total": total,
        "movements": moves,
        "suggestions": top_suggestions or extra_suggestions,
        "notes": [str(n) for n in (result.get("rag_notes") or [])],
    }


def report(result: dict, job_id: str, source_file: str, pages_available: Iterable[int] = (), rag_status: str = "ready") -> dict:
    return {
        "jobId": job_id,
        "sourceFile": source_file,
        "pagesAvailable": sorted(pages_available),
        "company": company(result),
        "warnings": [str(w) for w in (result.get("warnings") or [])],
        "statements": {"balanceSheet": lines(result, BALANCE), "income": lines(result, INCOME)},
        "missingFields": missing_fields(result),
        "checks": checks(result),
        "zscore": zscore(result),
        "rag": rag(result, rag_status),
        "benchmark": None,
        "forecast": None,
    }


# ------------------------------------------------------------------ benchmark and forecast

METRIC_LABELS = {
    "growth": ("Revenue growth", "pct"),
    "gross_margin": ("Gross margin", "pct"),
    "operating_margin": ("Operating margin", "pct"),
    "net_margin": ("Net margin", "pct"),
    "roa": ("Return on assets", "pct"),
    "current_ratio": ("Current ratio", "x"),
    "liabilities_to_equity": ("Liabilities / equity", "x"),
    "altman_z2": ("Altman Z''", "x"),
}


def _norm_pos(pos: Any) -> str | None:
    if pos in {"above", "within", "below"}:
        return str(pos)
    s = str(pos or "").lower()
    if "above" in s:
        return "above"
    if "below" in s:
        return "below"
    if "within" in s:
        return "within"
    return None


def benchmark(b: dict, sectors: list[str]) -> dict:
    """Normalizes both forte.benchmark() output and synthetic benchmark dicts."""
    raw_peers = b.get("peers")
    if isinstance(raw_peers, int):
        peers = list(b.get("peer_names") or [])
        n = raw_peers
    else:
        peers = list(raw_peers or b.get("peer_names") or [])
        n = len(peers)

    raw_metrics = b.get("metrics") or {}
    metrics = []
    for key, (label, kind) in METRIC_LABELS.items():
        m = raw_metrics.get(key) or raw_metrics.get(label)
        if not m:
            continue
        mn = int(m.get("n") or n)
        med = _num(m.get("median") if m.get("median") is not None else m.get("peer_median"))
        pmin = _num(m.get("min") if m.get("min") is not None else m.get("peer_min"))
        pmax = _num(m.get("max") if m.get("max") is not None else m.get("peer_max"))
        metrics.append({
            "key": key,
            "label": label,
            "kind": kind,
            "company": _num(m.get("company")),
            "peerMedian": med,
            "peerMin": pmin,
            "peerMax": pmax,
            "n": mn,
            "position": _norm_pos(m.get("position")),
            "rank": m.get("rank"),
            "reliability": "reasonable" if mn >= 8 else "indicative",
            "approx": bool(m.get("approx")),
        })

    caveat = b.get("caveat")
    if caveat is None and metrics:
        caveat = "Peers are matched on sector and revenue size only, not on business model. Treat the comparison as a rough guide."

    return {
        "sector": b.get("sector") or "",
        "tier": b.get("tier") or "Mid",
        "basis": b.get("basis") or "",
        "peerCount": n,
        "peerNames": peers,
        "adjacentPeers": list(b.get("adjacent_peers") or []),
        "sectorPeers": int(b.get("sector_peers") or n),
        "availableSectors": sectors,
        "warnings": [str(w) for w in (b.get("warnings") or [])],
        "caveat": caveat,
        "message": None if metrics else (b.get("message") or ("Peers were found, but none of this company's ratios could be compared (for example, no revenue or margins were extracted)." if n > 0 else "There are not enough peers in this sector and tier for a comparison.")),
        "metrics": metrics,
    }


FORECAST_LABELS = {
    "revenue": "Revenue",
    "total_assets": "Total assets",
    "operating_income": "Operating income",
    "net_income": "Net income",
    "total_equity": "Total equity",
    "total_liabilities": "Total liabilities",
}
METHOD_NOTE = (
    "A statistical projection learned from past company-years with an XGBoost model. It was scored on a later year than it was trained on and compared "
    "with the simplest rule, 'next year equals this year'. 'Beats last year by 10%' means 10% smaller errors than that rule. The 80% range should contain "
    "the real value about 80% of the time. This is an estimate, not advice, and not what the company has said."
)


def forecast(rows: list[dict], for_year: int, currency: str, trained_on: int, scorecard: list[dict], withheld: str | None = None) -> dict:
    """rows: [{key, last_actual, forecast, low, high, skill, history:[(year,value)]}] in FULL currency units."""
    out = []
    for r in rows:
        la, fc = _num(r.get("last_actual")), _num(r.get("forecast"))
        if la is None or fc is None:
            continue
        derived = r["key"] == "total_liabilities"
        out.append({
            "key": r["key"],
            "label": FORECAST_LABELS.get(r["key"], r["key"]),
            "lastActual": la,
            "forecast": fc,
            "changePct": _change(fc, la) or 0.0,
            "low": None if derived else _num(r.get("low")),
            "high": None if derived else _num(r.get("high")),
            "skillVsLastYear": None if derived else _num(r.get("skill")),
            "derived": derived,
            **({"note": "Derived: forecast total assets minus forecast total equity. No range."} if derived else {}),
            "history": [{"year": int(y), "value": float(v)} for y, v in (r.get("history") or [])],
        })
    return {
        "forYear": for_year,
        "currency": currency,
        "withheldReason": withheld,
        "rows": out,
        "scorecard": scorecard,
        "trainedOn": trained_on,
        "methodNote": METHOD_NOTE,
    }
