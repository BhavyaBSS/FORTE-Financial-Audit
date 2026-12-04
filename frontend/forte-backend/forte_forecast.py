"""FORTE forecasting module - predicts a company's next-year figures from the two latest years FORTE extracted.

How it works (one paragraph):
  Dataset-1 (SEC EDGAR, 2020-2025) is turned into "year t-1, year t -> year t+1" examples. Every input is a SCALE-FREE ratio or growth rate
  (margins, ROA, leverage, growth), so a $5M company and a $50B company can be learned by the same model. One XGBoost model per target predicts
  how much each figure will CHANGE next year (not the raw amount), and the change is turned back into a level. The balance sheet is kept
  consistent: liabilities = forecast assets - forecast equity. An 80% range comes from the model's own out-of-fold errors (cross-conformal).
  Every model is scored on a LATER year than it was trained on and compared with two naive baselines; the report says which items beat them.

Train + evaluate + save:   python forte_forecast.py train --data Forecasting_Dataset.xlsx --out forte_forecast_model.joblib
Use inside the notebook:   import forte_forecast as ff ; bundle = ff.load("forte_forecast_model.joblib") ; ff.forecast_from_result(result, bundle)
"""
__version__ = "1.0"

import argparse
import warnings

import joblib
import numpy as np
import pandas as pd
from sklearn.model_selection import GroupKFold
from xgboost import XGBRegressor

FIELDS = ["revenue", "gross_profit", "operating_income", "net_income", "total_assets", "total_liabilities", "total_equity", "cash"]
# Only fields FORTE itself extracts are used, so the model can be fed straight from a FORTE result.

# target name -> (kind, field, persistence feature = "the same change one year earlier")
#   "log"   : log(next / now)                       (always-positive quantities: revenue, total assets)
#   "delta" : (next - now) / total assets now       (quantities that can be negative or zero: profit, equity)
TARGETS = {
    "revenue":          ("log",   "revenue",          "rev_g"),
    "total_assets":     ("log",   "total_assets",     "ta_g"),
    "operating_income": ("delta", "operating_income", "d_oi"),
    "net_income":       ("delta", "net_income",       "d_ni"),
    "total_equity":     ("delta", "total_equity",     "d_eq"),
}
LABELS = dict(revenue="Revenue", total_assets="Total assets", operating_income="Operating income", net_income="Net income",
              total_equity="Total equity", total_liabilities="Total liabilities")

# FORTE's sector names -> a typical 2-digit SIC code (approximate; pass sic= for a precise value)
SECTOR_TO_SIC2 = {"Tech/SaaS": 73, "E-commerce": 59, "Manufacturing": 35, "Healthcare/Pharma": 28, "Financial Services/Fintech": 60,
                  "Consumer Goods & Food": 20, "Retail": 53, "Energy/Utilities": 49, "Media & Telecom": 48, "Transport & Logistics": 42}

XGB_PARAMS = dict(objective="reg:absoluteerror", n_estimators=300, learning_rate=0.05, max_depth=4, min_child_weight=10,
                  subsample=0.8, colsample_bytree=0.8, reg_lambda=5.0, tree_method="hist", n_jobs=-1, random_state=7)


# ----------------------------------------------------------------------------------------------------------------------
# data -> examples
# ----------------------------------------------------------------------------------------------------------------------
def load_dataset(path):
    """Dataset-1 as a DataFrame (xlsx or csv)."""
    if str(path).lower().endswith((".xlsx", ".xls")):
        df = pd.read_excel(path, sheet_name=0)
    else:
        df = pd.read_csv(path)
    df["fy"] = df["fy"].astype(int)
    return df


MIN_ASSETS = 1e6      # companies below $1M of total assets are shells: ratios scaled by their assets explode, so they are left out


def make_wide(df, with_next=True, min_assets=MIN_ASSETS):
    """One row per company-year t that also has year t-1 (and, for training, year t+1). Columns end in _t, _p (previous), _n (next)."""
    cols = ["cik", "fy", "sic", "ambiguous_match"] + FIELDS if "ambiguous_match" in df else ["cik", "fy", "sic"] + FIELDS
    base = df[cols].copy()
    if "ambiguous_match" not in base:
        base["ambiguous_match"] = False
    cur = base.rename(columns={f: f + "_t" for f in FIELDS}).rename(columns={"ambiguous_match": "amb_t"})
    prev = base.drop(columns="sic").assign(fy=lambda x: x.fy + 1).rename(columns={f: f + "_p" for f in FIELDS}).rename(columns={"ambiguous_match": "amb_p"})
    w = cur.merge(prev, on=["cik", "fy"], how="inner")
    if with_next:
        nxt = base.drop(columns="sic").assign(fy=lambda x: x.fy - 1).rename(columns={f: f + "_n" for f in FIELDS}).rename(columns={"ambiguous_match": "amb_n"})
        w = w.merge(nxt, on=["cik", "fy"], how="inner")
        w["clean"] = ~(w.amb_t.astype(bool) | w.amb_p.astype(bool) | w.amb_n.astype(bool))
    else:
        w["clean"] = ~(w.amb_t.astype(bool) | w.amb_p.astype(bool))
    return w[(w.total_assets_t >= min_assets) & (w.total_assets_p >= min_assets)].reset_index(drop=True)


def _div(a, b):
    return (a / b).where(b > 0)


def _log_growth(a, b):
    r = (a / b).where((a > 0) & (b > 0))
    return np.log(r)


def make_features(w, fx=1.0):
    """Scale-free inputs. Only the latest two years (t and t-1) are used - that is all a FORTE run can supply for the balance sheet."""
    g = lambda f, s: pd.to_numeric(w[f"{f}_{s}"], errors="coerce")
    rev_t, rev_p, ta_t, ta_p = g("revenue", "t"), g("revenue", "p"), g("total_assets", "t"), g("total_assets", "p")
    oi_t, oi_p, ni_t, ni_p = g("operating_income", "t"), g("operating_income", "p"), g("net_income", "t"), g("net_income", "p")
    eq_t, eq_p, tl_t, cash_t, gp_t = g("total_equity", "t"), g("total_equity", "p"), g("total_liabilities", "t"), g("cash", "t"), g("gross_profit", "t")
    X = pd.DataFrame(index=w.index)
    X["size_assets"] = np.log10((ta_t * fx).where(ta_t * fx > 0))
    X["size_revenue"] = np.log10((rev_t * fx).where(rev_t * fx > 0))
    X["rev_g"] = _log_growth(rev_t, rev_p)
    X["ta_g"] = _log_growth(ta_t, ta_p)
    X["gross_margin"] = _div(gp_t, rev_t)
    X["op_margin"], X["op_margin_p"] = _div(oi_t, rev_t), _div(oi_p, rev_p)
    X["net_margin"], X["net_margin_p"] = _div(ni_t, rev_t), _div(ni_p, rev_p)
    X["roa"], X["roa_p"] = _div(ni_t, ta_t), _div(ni_p, ta_p)
    X["op_roa"], X["op_roa_p"] = _div(oi_t, ta_t), _div(oi_p, ta_p)
    X["eq_ratio"], X["eq_ratio_p"] = _div(eq_t, ta_t), _div(eq_p, ta_p)
    X["liab_ratio"] = _div(tl_t.fillna(ta_t - eq_t), ta_t)            # liabilities / assets (derived from equity when not printed)
    X["cash_ratio"] = _div(cash_t, ta_t)
    X["turnover"] = _div(rev_t, ta_t)
    X["d_roa"] = X["roa"] - X["roa_p"]
    X["d_ni"] = _div(ni_t - ni_p, ta_p)           # last year's change, same scale as the targets (persistence baseline)
    X["d_oi"] = _div(oi_t - oi_p, ta_p)
    X["d_eq"] = _div(eq_t - eq_p, ta_p)
    X["loss_making"] = (ni_t < 0).astype(float).where(ni_t.notna())
    X["sic2"] = pd.to_numeric(w["sic"], errors="coerce") // 100
    return X.replace([np.inf, -np.inf], np.nan)


def make_targets(w):
    g = lambda f, s: pd.to_numeric(w[f"{f}_{s}"], errors="coerce")
    ta_t = g("total_assets", "t")
    Y = pd.DataFrame(index=w.index)
    for name, (kind, field, _) in TARGETS.items():
        now, nxt = g(field, "t"), g(field, "n")
        Y[name] = _log_growth(nxt, now) if kind == "log" else _div(nxt - now, ta_t)
    return Y.replace([np.inf, -np.inf], np.nan)


def _bounds(X, lo=0.01, hi=0.99):
    return {c: (float(X[c].quantile(lo)), float(X[c].quantile(hi))) for c in X.columns if X[c].notna().sum() > 20}


def _clip(X, bounds):
    X = X.copy()
    for c, (a, b) in bounds.items():
        if c in X:
            X[c] = X[c].clip(a, b)
    return X


# ----------------------------------------------------------------------------------------------------------------------
# training, evaluation
# ----------------------------------------------------------------------------------------------------------------------
def _fit(X, y):
    return XGBRegressor(**XGB_PARAMS).fit(X, y)


def _oof_predict(X, y, groups, folds=5, params=None):
    out = pd.Series(np.nan, index=y.index)
    for tr, te in GroupKFold(n_splits=folds).split(X, y, groups):
        m = XGBRegressor(**{**XGB_PARAMS, **(params or {})}).fit(X.iloc[tr], y.iloc[tr])
        out.iloc[te] = m.predict(X.iloc[te])
    return out


SCALE_PARAMS = dict(objective="reg:squarederror", n_estimators=150, max_depth=3, min_child_weight=20)


def _interval_model(X, y, groups, qs=(0.1, 0.9)):
    """The 80% range. A volatile biotech and a stable software firm do not have the same error, so the width depends on the company:
      1. out-of-fold errors  (each company is predicted by a model that never saw it)
      2. a small second model learns how big the error is for companies that look like this one  ("scale")
      3. errors divided by that scale are comparable across companies; their 10th/90th percentile is the range in "scale units"
    range = forecast + [q10, q90] x scale(company)."""
    res = y - _oof_predict(X, y, groups)
    ares = res.abs()
    floor = float(ares.median()) * 0.15
    scale_oof = _oof_predict(X, ares, groups, params=SCALE_PARAMS).clip(lower=floor)
    z = res / scale_oof
    scale_model = XGBRegressor(**{**XGB_PARAMS, **SCALE_PARAMS}).fit(X, ares)
    return dict(q={str(q): float(z.quantile(q)) for q in qs}, scale_model=scale_model, floor=floor)


def _range(im, X, yh):
    """(low, high) for predictions yh given the interval model of that target."""
    sc = np.maximum(im["scale_model"].predict(X), im["floor"])
    return yh + im["q"]["0.1"] * sc, yh + im["q"]["0.9"] * sc


def _train_targets(w, X, Y, train_mask, bounds, verbose=True):
    models, qres = {}, {}
    for name in TARGETS:
        m = train_mask & Y[name].notna()
        y = Y.loc[m, name]
        lo, hi = y.quantile(0.01), y.quantile(0.99)
        y = y.clip(lo, hi)                                               # extreme values (data errors, mergers) must not steer the model
        Xi = _clip(X.loc[m], bounds)
        qres[name] = _interval_model(Xi, y, w.loc[m, "cik"])
        models[name] = _fit(Xi, y)
        if verbose:
            print(f"  trained {name:17s} on {m.sum():6d} examples")
    return models, qres


def _score(name, y_true, y_hat, y_naive, y_pers, now_level=None):
    """Errors on the model's own scale, plus skill (1 - model error / naive error; above 0 means better than the naive rule)."""
    ok = y_true.notna() & pd.Series(y_hat, index=y_true.index).notna()
    yt, yh = y_true[ok], pd.Series(y_hat, index=y_true.index)[ok]
    mae = float((yt - yh).abs().mean())
    out = dict(item=name, n=int(ok.sum()), mae_model=mae, mae_same_as_last_year=float(yt.abs().mean()))
    out["skill_vs_same_as_last_year"] = 1 - mae / out["mae_same_as_last_year"]
    pr = y_pers[ok]
    ok2 = pr.notna()
    if ok2.sum() > 0:
        out["mae_repeat_last_change"] = float((yt[ok2] - pr[ok2]).abs().mean())
        out["skill_vs_repeat_last_change"] = 1 - float((yt[ok2] - yh[ok2]).abs().mean()) / out["mae_repeat_last_change"]
    out["direction_correct"] = float((np.sign(yt) == np.sign(yh)).mean())
    return out


def train_and_evaluate(path, include_review=False, test_years=(2023, 2024), verbose=True):
    """1. build examples   2. train on the years BEFORE each test year   3. score on the test year   4. retrain on everything for use.
    Test years are 'year t' (the model predicts year t+1): 2023 -> predicts FY2024 (large test), 2024 -> predicts FY2025 (small: FY2025 is partial)."""
    df = load_dataset(path)
    w = make_wide(df, with_next=True)
    X_raw = make_features(w)
    Y = make_targets(w)
    use = w["clean"] | include_review                                      # examples allowed in TRAINING
    report = []
    if verbose:
        print(f"examples: {len(w)} company-years with a previous and a next year ({int(w.clean.sum())} fully HIGH-confidence); "
              f"training uses {'all' if include_review else 'HIGH-confidence only'}; testing always uses HIGH-confidence only")
    for ty in test_years:
        tr = (w.fy < ty) & use
        te = (w.fy == ty) & w["clean"]
        if tr.sum() < 500 or te.sum() < 30:
            continue
        bounds = _bounds(X_raw[tr])
        if verbose:
            print(f"\n== test: year {ty} -> {ty + 1}  (train on years < {ty}: {int(tr.sum())} examples; test: {int(te.sum())})")
        models, qres = _train_targets(w, X_raw, Y, tr, bounds, verbose)
        Xte = _clip(X_raw.loc[te], bounds)
        for name, (kind, field, pers) in TARGETS.items():
            yt = Y.loc[te, name]
            yh = pd.Series(models[name].predict(Xte), index=Xte.index)
            row = _score(name, yt, yh, None, X_raw.loc[te, pers])
            ok = yt.notna()
            lo, hi = _range(qres[name], Xte, yh.values)
            lo, hi = pd.Series(lo, index=yh.index), pd.Series(hi, index=yh.index)
            row["range_covers_truth"] = float(((yt[ok] >= lo[ok]) & (yt[ok] <= hi[ok])).mean())
            row["median_range_width"] = float((hi - lo).median())
            if kind == "log":      # percentage error on the actual amount
                row["median_pct_error"] = float((np.expm1(yh[ok] - yt[ok])).abs().median())
                row["median_pct_error_same_as_last_year"] = float((np.expm1(-yt[ok])).abs().median())
            row["test_year"] = ty
            report.append(row)
    rep = pd.DataFrame(report)

    # final model: every example available (no test year held out)
    bounds = _bounds(X_raw[use])
    if verbose:
        print("\n== final models (trained on all years, used by forecast_from_result)")
    models, qres = _train_targets(w, X_raw, Y, use, bounds, verbose)
    bundle = dict(version=__version__, models=models, residual_quantiles=qres, bounds=bounds, features=list(X_raw.columns),
                  metrics=rep, trained_on=int(use.sum()), include_review=include_review)
    if verbose and len(rep):
        show(rep)
    return bundle


def show(rep):
    """Plain-language scorecard."""
    if rep is None or not len(rep):
        print("no evaluation available")
        return
    pd.set_option("display.width", 200)
    for ty, g in rep.groupby("test_year"):
        print(f"\nScorecard - predicting FY{int(ty) + 1} from FY{int(ty)} (model trained on earlier years only)")
        t = g[["item", "n", "skill_vs_same_as_last_year", "skill_vs_repeat_last_change", "direction_correct", "range_covers_truth"]].copy()
        t["item"] = t["item"].map(lambda k: LABELS.get(k, k))
        t.columns = ["item", "n", "beats 'same as last yr' by", "beats 'repeat last change' by", "direction right", "80% range holds"]
        for c in t.columns[2:]:
            t[c] = t[c].map(lambda v: "-" if pd.isna(v) else f"{v:+.0%}" if "beats" in c else f"{v:.0%}")
        print(t.to_string(index=False))
    print("\n'beats ... by' > 0 means the model made smaller errors than the naive rule; <= 0 means it adds nothing for that item.")


def save(bundle, path):
    joblib.dump(bundle, path)


def load(path):
    return joblib.load(path)


# ----------------------------------------------------------------------------------------------------------------------
# use on a FORTE result
# ----------------------------------------------------------------------------------------------------------------------
def _fx(currency, fx_to_usd):
    if fx_to_usd:
        return float(fx_to_usd)
    try:
        import forte
        return float(forte.FX_TO_USD.get(currency or "", 1.0))
    except Exception:
        return 1.0


def forecast_from_result(result, bundle, sic=None, fx_to_usd=None, show_table=True):
    """Next-year forecast for the company in a FORTE result (run_forte(...) output). Uses the two latest years that have total assets.
    Returns a DataFrame; amounts are in the report's own currency, in full units. Withheld if FORTE's own checks failed."""
    meta = result.get("meta") or {}
    if meta.get("gated"):
        msg = f"Forecast withheld: the extracted numbers failed a hard check ({meta['gated']})."
        print(msg)
        return pd.DataFrame()
    fin = result.get("financials") or {}
    years = sorted({int(y) for d in fin.values() for y in d})
    ta = fin.get("total_assets") or {}
    ty = next((y for y in sorted(years, reverse=True) if str(y) in ta and str(y - 1) in ta), None)
    if ty is None:
        print("Forecast not possible: need total assets for two consecutive years.")
        return pd.DataFrame()
    if str(ty) in {str(b) for b in meta.get("blocked_years", [])}:
        print(f"Forecast withheld: FY{ty} failed a hard check.")
        return pd.DataFrame()
    val = lambda f, y: (fin.get(f) or {}).get(str(y))
    row = {"cik": 0, "fy": ty, "sic": np.nan, "amb_t": False, "amb_p": False}
    for f in FIELDS:
        row[f + "_t"], row[f + "_p"] = val(f, ty), val(f, ty - 1)
    sector = (result.get("classification") or {}).get("sector")
    row["sic"] = float(sic) if sic else float(SECTOR_TO_SIC2.get(sector, np.nan)) * 100 if sector in SECTOR_TO_SIC2 else np.nan
    w = pd.DataFrame([row])
    for c in w.columns:
        if c.endswith(("_t", "_p")) and c[:-2] in FIELDS:
            w[c] = pd.to_numeric(w[c], errors="coerce")
    fx = _fx(meta.get("currency"), fx_to_usd)
    if (w.total_assets_t.iloc[0] or 0) * fx < MIN_ASSETS:
        print("Forecast withheld: total assets are under $1M, below the size range the model was trained on.")
        return pd.DataFrame()
    X = _clip(make_features(w, fx=fx)[bundle["features"]], bundle["bounds"])
    rows, metrics = [], bundle.get("metrics")
    ta_t = w.total_assets_t.iloc[0]
    pred = {}
    for name, (kind, field, _) in TARGETS.items():
        now = w[f"{field}_t"].iloc[0]
        if pd.isna(now) or (kind == "log" and now <= 0):
            continue
        yh = float(bundle["models"][name].predict(X)[0])
        lo_y, hi_y = (float(v[0]) for v in _range(bundle["residual_quantiles"][name], X, np.array([yh])))
        f = (lambda y: now * np.exp(y)) if kind == "log" else (lambda y: now + y * ta_t)
        pred[name] = f(yh)
        skill = np.nan
        if metrics is not None and len(metrics):
            m = metrics[metrics.item == name]
            skill = float(m.sort_values("n").skill_vs_same_as_last_year.iloc[-1]) if len(m) else np.nan     # from the largest test year
        rows.append(dict(item=LABELS[name], **{f"FY{ty} (reported)": now, f"FY{ty + 1} (forecast)": pred[name], "change": (pred[name] - now) / abs(now) if now else np.nan,
                                              "low (80%)": f(lo_y), "high (80%)": f(hi_y),
                                              "reliability": ("not better than 'same as last year'" if skill <= 0 else f"beats 'same as last year' by {skill:.0%} (tested)") if not pd.isna(skill) else "n/a"}))
    if "total_assets" in pred and "total_equity" in pred:           # keep the balance sheet consistent
        tl_now = val("total_liabilities", ty)
        tl = pred["total_assets"] - pred["total_equity"]
        rows.append(dict(item=LABELS["total_liabilities"], **{f"FY{ty} (reported)": tl_now, f"FY{ty + 1} (forecast)": tl,
                                                              "change": (tl - tl_now) / abs(tl_now) if tl_now else np.nan,
                                                              "low (80%)": np.nan, "high (80%)": np.nan, "reliability": "derived: forecast assets - forecast equity"}))
    out = pd.DataFrame(rows)
    if show_table and len(out):
        cur = meta.get("currency") or "report currency"
        print(f"Forecast for FY{ty + 1} ({cur}, full units). A statistical projection from patterns in {bundle['trained_on']:,} past company-years - not advice, and not what the company has said.")
        disp = out.copy()
        for c in [c for c in disp.columns if c.startswith("FY") or c.endswith("(80%)")]:
            disp[c] = disp[c].map(lambda v: "-" if pd.isna(v) else f"{v:,.0f}")
        disp["change"] = out["change"].map(lambda v: "-" if pd.isna(v) else f"{v:+.1%}")
        print(disp.to_string(index=False))
    return out


# ----------------------------------------------------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="FORTE forecasting: train, evaluate, save.")
    ap.add_argument("cmd", choices=["train"])
    ap.add_argument("--data", required=True, help="Forecasting_Dataset.xlsx or the Dataset-1 CSV")
    ap.add_argument("--out", default="forte_forecast_model.joblib")
    ap.add_argument("--include-review", action="store_true", help="also train on REVIEW (ambiguous-match) rows")
    a = ap.parse_args(argv)
    b = train_and_evaluate(a.data, include_review=a.include_review)
    save(b, a.out)
    print(f"\nsaved {a.out}")


if __name__ == "__main__":
    warnings.filterwarnings("ignore", category=FutureWarning)
    main()
