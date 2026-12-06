"""FORTE - Financial Observation, Reporting & Trend Evaluation: extraction + RAG engine.

Branch 1 (numbers): statement pages -> 5 extraction methods with majority vote -> canonical fields -> validate -> ratios + Altman Z''.
Branch 2 (text): structural chunks -> embeddings -> FAISS -> LLM -> quote verified against the report.

Library use:  from forte import run_forte, groq_llm ;  run_forte("report.pdf", llm_fn=groq_llm(key), out_dir="out")
CLI:          python forte.py report.pdf --out out
"""
__version__ = "7.11"

# v7.11 - built from the review of five real reports (1Spatial plc, Ensign Group, Loop Media, Hindustan Unilever, Mahindra & Mahindra).
#   * Indian reports: "Rupees crores" / "(All amounts in Rs. crores ...)" units, two-panel pages, the Note column, unlabelled subtotals (current
#     assets, current liabilities, equity), total equity including non-controlling interests, "Other equity" as a labelled stand-in for retained earnings.
#   * Liabilities printed in brackets are normalised (positive) and the balance identity is re-checked after the repair.
#   * The statement-page finder no longer picks a segment table that merely sits under a statement-like caption (Ensign), and both statements
#     must come from the same set of accounts (consolidated or standalone).
#   * A failed hard check (balance identity, negative revenue, a misread-column jump, mixed accounts) now STOPS the Z'' zone, the explanations and
#     the tier instead of printing them on bad inputs.
#   * Tier: "Unknown" when revenue is missing/invalid or the unit is doubtful; the FX rate used is shown. Sector must be confirmed when the call is a tie.
#   * Company name from page headers / the auditor's addressee line; dashboard: crore display, off-scale Z'' gauge, loss deltas, basis label.
#   * run_forte(..., sector=, tier=) and benchmark(..., sector=) to confirm a tied sector call; benchmark warns on < 5 peers and on a currency no peer reports in.



import os, re, json, textwrap, time, math, hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np
import pandas as pd
import pymupdf          # PyMuPDF
import pdfplumber
try:
    import faiss
except ImportError:
    faiss = None
from rapidfuzz import fuzz, process

try:
    import camelot
    HAVE_CAMELOT = True
except Exception:
    HAVE_CAMELOT = False

CFG = dict(
    min_text_chars_per_page=50,      # below this a page counts as "no text layer"
    scanned_page_fraction=0.5,       # more than this share of empty pages => scanned PDF
    min_numeric_tokens=20,           # a statement page must be number-dense (filters TOC pages)
    balance_tol=0.005,               # 0.5% tolerance for accounting-identity checks
    embed_model="BAAI/bge-small-en-v1.5",
    gemini_embed_model="gemini-embedding-001",
    chunk_max_chars=1500,
    chunk_min_chars=200,
    top_k=6,                         # passages sent to the LLM per movement
    rag_candidate_k=18,              # hybrid dense/BM25 candidate pool before deterministic reranking
    rag_mode="context",              # "context": the model reads the report's commentary once and explains every movement (default); "retrieval": top-k passages per movement
    ctx_max_chars=None,              # size of the commentary sent to the model; None = provider default (Gemini 240k chars, Groq 22k chars, other 100k)
    ctx_per_move_k=4,                # extra closest passages per movement (notes, acquisitions, debt...) added to the commentary
    rag_second_look=True,            # context mode: a movement the batch call left unexplained is asked again alone on its closest passages
    rag_second_pass=True,            # when the model finds nothing, look again in the management-review narrative once
    rag_judge=True,                  # a second, independent model call reviews whether each accepted quote really states a cause of its movement
    rag_components=True,             # total assets / total liabilities the report does not explain: explain their big components (non-current assets, current liabilities...) instead
    rag_suggestions=True,            # movements the report does not explain get clearly labelled LLM suggestions (numbers-based, NOT evidence)
    component_min_share=0.25,        # a component is explained only if it carries at least this share of the parent movement
    component_max=2,                 # at most this many components per parent
    component_cover=0.5,             # the parent becomes 'partial' when verified components carry at least this share of its movement
    suggest_max=3,                   # hypotheses per movement
    rag_bm25_weight=0.28,            # lexical score blended with dense similarity
    rag_dense_weight=0.72,
    rag_window_weight=0.25,          # 3-sentence passage window BM25 weight so long chunks don't dilute causal sentences
    rag_max_quotes=3,                # independently verified supporting quotes per explanation
    movement_threshold=0.10,         # totals (net income, assets...) are explained only for moves this large
    driver_threshold=0.05,           # line items the MD&A discusses (revenue, cost of revenue, S&M, R&D, G&A): 5%
    max_movements=6,
    gemini_model=os.environ.get("FORTE_GEMINI_MODEL", "gemini-2.5-flash"),
    gemini_fallback=os.environ.get("FORTE_GEMINI_FALLBACK", "gemini-2.5-flash-lite"),
    groq_model=os.environ.get("FORTE_GROQ_MODEL", "openai/gpt-oss-120b"),
)


# ---------- text-layer check + OCR repair ----------
# Some PDFs look fine on screen but have an unreadable text layer (broken font encoding: the text extracts as
# gibberish). Digital extraction then finds nothing, silently. We detect that and OCR only the affected pages.
_COMMON_WORDS = set("the of and to in a for is on that by with as at from or an be are our we was were this which its it "
                    "not have has total net year ended".split())


def page_text_state(text):
    """'ok' | 'empty' | 'garbled' for one page's extracted text."""
    t = text or ""
    if len(t.strip()) < CFG["min_text_chars_per_page"]:
        return "empty"
    toks = re.findall(r"[A-Za-z]{2,}", t.lower())
    flat = re.sub(r"\s", "", t)
    symbols = sum(1 for ch in flat if not ch.isalnum()) / max(len(flat), 1)
    common = sum(w in _COMMON_WORDS for w in toks) / len(toks) if toks else 0.0
    if len(toks) >= 20 and common < 0.04:        # real English/financial text is full of these short words
        return "garbled"
    if symbols > 0.35 and common < 0.10:
        return "garbled"
    return "ok"


def text_layer_report(pdf_path):
    doc = pymupdf.open(pdf_path)
    states = [page_text_state(p.get_text()) for p in doc]
    return states, len(doc)


def ensure_readable(pdf_path, out_dir=".", dpi=160, workers=None, force=False, min_garbled=None):
    """Return (path_to_use, ocr_pages). If some pages have an unreadable text layer (or the whole PDF is scanned),
    those pages are OCR'd with Tesseract into a searchable copy; good pages keep their original text.
    ocr_pages are 1-indexed. Needs: apt-get install tesseract-ocr ; pip install pytesseract.
    A lone garbled page (typically a signature page with names) is ignored: repair starts at `min_garbled`
    pages (default max(3, 10% of the document))."""
    states, n = text_layer_report(pdf_path)
    scanned = states.count("empty") / max(n, 1) > CFG["scanned_page_fraction"]
    garbled = [i for i, s in enumerate(states) if s == "garbled"]
    need = min_garbled if min_garbled is not None else max(3, math.ceil(0.1 * n))
    bad = sorted(set((garbled if len(garbled) >= need else []) +
                     ([i for i, s in enumerate(states) if s == "empty"] if scanned else [])))
    if not bad:
        return pdf_path, []
    os.makedirs(out_dir, exist_ok=True)
    tag = hashlib.md5(",".join(map(str, bad)).encode()).hexdigest()[:6]
    cached = os.path.join(out_dir, f"{os.path.splitext(os.path.basename(pdf_path))[0]}.ocr-{tag}.pdf")
    if not force and os.path.exists(cached) and os.path.getmtime(cached) >= os.path.getmtime(pdf_path):
        return cached, [i + 1 for i in bad]
    try:
        import pytesseract, io
        from PIL import Image
        from concurrent.futures import ThreadPoolExecutor
        pytesseract.get_tesseract_version()
    except Exception as e:
        raise RuntimeError(
            f"{len(bad)} of {n} pages have an unreadable text layer and need OCR, but Tesseract is not available "
            f"({e}). In Colab run:  !apt-get -qq install -y tesseract-ocr  and  %pip install -q pytesseract") from e
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")       # one thread per tesseract process; we parallelise pages instead
    src = pymupdf.open(pdf_path)

    def ocr_page(i):
        pm = src[i].get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
        img = Image.open(io.BytesIO(pm.tobytes("png")))
        return i, pytesseract.image_to_pdf_or_hocr(img, extension="pdf", config="--psm 6")

    with ThreadPoolExecutor(max_workers=workers or max(os.cpu_count() or 1, 1)) as ex:
        done = dict(ex.map(ocr_page, bad))
    out = pymupdf.open()
    for i in range(n):
        if i in done:
            ocr = pymupdf.open("pdf", done[i])
            out.new_page(width=src[i].rect.width, height=src[i].rect.height)
            out[-1].show_pdf_page(out[-1].rect, ocr, 0)        # scale the OCR page back to the original page size
        else:
            out.insert_pdf(src, from_page=i, to_page=i)
    out.save(cached, garbage=3, deflate=True)
    return cached, [i + 1 for i in bad]


# ---------- number parsing ----------
CURRENCY_TOKENS = {"$", "€", "£", "₹", "Rs", "Rs.", "US$"}
DASH_TOKENS = {"—", "–", "-", "−", "--"}
NUM_RE = re.compile(r"^\(?-?[$€£₹]?\(?\d[\d,'’]*(?:\.\d+)?\)?%?$")


_OCR_CUR = re.compile(r"^[§$€£S]{1,3}$")        # OCR reads "$" as "§", "§$", "S"


def is_cur(t):
    return t in CURRENCY_TOKENS or bool(_OCR_CUR.match(t)) and any(c in t for c in "§$€£")


def fix_parens(line):
    """'(3,588,000 )' and '( 3,588 )' -> '(3,588,000)': some PDFs put a space before the closing parenthesis."""
    return re.sub(r"\(\s*(\d[\d,.'’]*)\s*\)", r"(\1)", line)


def parse_number(tok):
    """'(1,234)' -> -1234.0, '$5.5' -> 5.5, '—' -> 0.0, anything else -> None."""
    t = tok.strip().replace("−", "-")
    if re.search(r"\d[.,]\d", t):                           # OCR leaves a trailing mark on amounts: "7,089.7,", "566.2."
        t = re.sub(r"(?<=\d)[.,;:]+(?=\)?%?$)", "", t)
    if t in DASH_TOKENS:
        return 0.0
    if not NUM_RE.match(t):
        return None
    neg = t.startswith("(") or t.startswith("-") or "(" in t[:3]
    digits = re.sub(r"[^\d.]", "", t)
    if not digits or digits == ".":
        return None
    v = float(digits)
    return -v if neg else v


@dataclass
class Row:
    label: str
    values: list
    page: int          # 0-indexed
    pct_cols: tuple = ()


def has_percent_columns(text):
    """Does the page print a '%' (share of total) or '% change' column next to the amounts?"""
    low = text.lower()
    return len(re.findall(r"(?m)^\s*%\s*$", text)) >= 2 or bool(
        re.search(r"%\s+of\s+(?:total|net sales|net revenues?|revenues?|sales)|percent(?:age)? of (?:total|net sales|revenues?)|"
                  r"(?:change|chg|var(?:iance)?)\s*(?:in\s*)?%|%\s*(?:change|chg|var(?:iance)?)", low[:3000]))


def has_change_columns(text):
    """Does the statement header include a Change / Variance column alongside the years?"""
    low = text[:3000].lower()
    return bool(re.search(r"\b(?:change|chg|var(?:iance)?|diff(?:erence)?)\b", low))


def strip_percent_columns(values, ncol, pct_page, pct_cols=(), change_page=False):
    """Drop explicit '%' tokens, interleaved '% of total' columns, or trailing Change / % columns."""
    vals = list(values)
    if pct_cols:
        pct_set = set(pct_cols)
        kept = [v for idx, v in enumerate(vals) if idx not in pct_set]
        if len(kept) >= ncol or (len(vals) > len(kept)):
            vals = kept
    if pct_page and ncol >= 1 and len(vals) == 2 * ncol and all(abs(v) <= 100 for v in vals[1::2]):
        return vals[0::2]
    if ncol >= 2 and (pct_page or change_page) and len(vals) > ncol:
        tol = max(1.0, 0.02 * max(abs(vals[0]), abs(vals[1]), 1.0))
        if len(vals) == ncol + 2:
            d_ok = abs(vals[-2] - (vals[0] - vals[1])) <= tol or abs(vals[-2] - (vals[1] - vals[0])) <= tol
            if d_ok and abs(vals[-1]) <= 500:
                return vals[:ncol]
        if len(vals) == ncol + 1:
            d_ok = abs(vals[-1] - (vals[0] - vals[1])) <= tol or abs(vals[-1] - (vals[1] - vals[0])) <= tol
            p_ok = vals[1] != 0 and abs(abs(vals[-1]) - abs((vals[0] - vals[1]) / vals[1] * 100)) <= 2.5
            pct_like = pct_page and abs(vals[-1]) <= 100 and max(abs(v) for v in vals[:ncol]) > 100
            if d_ok or p_ok or pct_like:
                return vals[:ncol]
    return vals


def parse_line(line, page):
    """Split 'Total assets .... $ 1,234 $ 1,100' into a label and its trailing numbers."""
    toks = fix_parens(line.replace("\xa0", " ")).split()
    vals, pct_rev, i = [], [], len(toks)
    saw_pct = False
    while i > 0:
        t = toks[i - 1]
        if t == "%":
            saw_pct = True
            i -= 1
            continue
        if is_cur(t):
            i -= 1
            continue
        has_pct_suffix = t.endswith("%")
        v = parse_number(t[:-1] if has_pct_suffix else t)
        if v is None:
            break
        vals.insert(0, v)
        pct_rev.append(saw_pct or has_pct_suffix)
        saw_pct = False
        i -= 1
    n_vals = len(vals)
    pct_cols = tuple(n_vals - 1 - k for k, is_p in enumerate(pct_rev) if is_p)
    pct_cols = tuple(sorted(pct_cols))
    lt = toks[:i]
    while len(lt) >= 2 and len(toks) - len(lt) < 3 and re.match(r"^(?:[A-Za-z]{1,2}\d{1,3}[a-z]?|\d{1,2}(?:\.\d{1,2}){2,3}),?$", lt[-1]) \
            and sum(1 for t in lt[:-1] if re.search(r"[A-Za-z]{3}", t)) >= 1:
        lt = lt[:-1]                                           # note reference column ("G23", "P2")
    label = " ".join(lt).strip(" .:·$,")
    label = re.sub(r"\.{2,}.*$", "", label).strip()          # dot leaders
    label = re.sub(r"\s*\(\d\)\s*$", "", label)               # footnote marker like (1)
    label = re.sub(r"(?<=[a-z]{3})\d$", "", label)           # glued footnote digit: "expenses1"
    if not vals or not re.search(r"[A-Za-z]{3}", label):
        return None
    if re.search(r"\([^)]*$", label):                           # "Total retained earnings (Note" + "13 4,064,922 66.3 3,880,561 67.2": the line break cut the note reference,
        while len(vals) >= 3 and float(vals[0]).is_integer() and 0 < vals[0] <= 99:   # so its number leads the values and must not be read as an amount
            vals = vals[1:]
            pct_cols = tuple(idx - 1 for idx in pct_cols if idx > 0)
    return Row(label, vals, page, pct_cols=pct_cols)


# ---------- scale / currency / years ----------
_OPEN = r"\(\s*(?:(?:us|u\.s\.)?\s*\$\s*|usd\s*|rs\.?\s*|inr\s*|\u20b9\s*)?"      # "(", "($", "(US$", "(Rs.", "(INR"
_IN = r"(?:(?:us|u\.s\.)\s*)?(?:usd\s+|dollars\s+|\$\s*|rs\.?\s*|inr\s+|\u20b9\s*|rupees\s+)?"      # "in USD millions", "in $ millions", "in Rs. crores"
_INR = r"(?:\b(?:rupees|rs\.?|inr)|\u20b9)\s*(?:in\s+)?"                                  # "Rupees crores", "Rs. in lakhs", "Rs crore" (no "in" before it)
_CURW = (r"(?:(?:u\.?s\.?|australian|canadian|hong kong|singapore|new zealand) )?(?:dollars|euros?|yen|pounds(?: sterling)?|"
         r"francs|rupees|kron(?:or|er|e|a)|yuan|renminbi|rmb|baht|pesos|reais|rand|dirhams|riyals|ringgit|zloty|forints?)")
SCALE_PATTERNS = [   # a unit in parentheses may be followed by more words: "(MILLIONS, EXCEPT PER SHARE DATA)"
    (r"in\s+" + _IN + r"billions?|" + _OPEN + r"billions?\b|\$\s*billions?|billions? of " + _CURW + r"|" + _INR + r"billions?\b", 1e9),
    (r"in\s+" + _IN + r"millions?|" + _OPEN + r"millions?\b|\$\s*millions?|millions? of " + _CURW +
     r"|\b(?:sek|dkk|nok|eur|usd|gbp|chf|aud|cad|nzd|inr|jpy|cny)\s*(?:m|mn|mm|mill?(?:ions?)?\.?)\b|\bm(?:sek|dkk|nok|eur|usd|gbp|chf|aud|cad)\b"
     r"|[\u00a3\u20ac$]\s?m\b|\u00a3\s?million|" + _INR + r"millions?\b", 1e6),
    (r"in\s+" + _IN + r"thousands?|" + _OPEN + r"thousands?\b|\$\s*000s?\b|\(\$?000s?\)|000's|thousands? of " + _CURW +
     r"|[\u00a3\u20ac$]\s?'000s?|\b1[ ,.]?000\s+(?:sek|dkk|nok|eur|usd|gbp|chf|aud|cad)\b|\b(?:sek|dkk|nok|eur|usd|gbp|chf|aud|cad)\s*(?:'000|000s?|k|t)\b"
     r"|\b[tk](?:sek|dkk|nok|eur|usd|gbp|chf|aud|cad)\b|\b(?:eur|usd|gbp|chf|aud|cad)\s*thousand|" + _INR + r"thousands?\b", 1e3),
    (r"in\s+" + _IN + r"crores?|" + _OPEN + r"crores?\b|" + _INR + r"crores?\b", 1e7),
    (r"in\s+" + _IN + r"lakhs?|" + _OPEN + r"lakhs?\b|" + _INR + r"(?:lakhs?|lacs?)\b", 1e5),
]


def detect_scale(text):
    """Return the multiplier named earliest on the page ('in thousands' -> 1000), or None."""
    low = text.lower().replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    best = None
    for pat, mult in SCALE_PATTERNS:
        m = re.search(pat, low)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), mult)
    return best[1] if best else None


_ISO = ["SEK", "DKK", "NOK", "CHF", "AUD", "CAD", "NZD", "SGD", "HKD", "JPY", "CNY", "ZAR", "EUR", "USD", "GBP", "INR"]
# a bare "$" is ambiguous: these words in the report say which dollar it is
_DOLLAR_HINTS = {"AUD": r"\bASX\b|\bA\$|Australian dollar|\bPty\b|\bAUD\b|ABN \d", "CAD": r"\bTSX\b|\bC\$|Canadian dollar|\bCAD\b",
                 "NZD": r"\bNZX\b|\bNZ\$|New Zealand dollar|\bNZD\b", "SGD": r"\bS\$|Singapore dollar|\bSGD\b",
                 "HKD": r"\bHK\$|Hong Kong dollar|\bHKD\b"}


_CUR_WORDS = {"EUR": r"euros?", "JPY": r"yen", "GBP": r"pounds(?: sterling)?|sterling", "CHF": r"swiss francs?|francs",
              "INR": r"rupees", "CNY": r"renminbi|yuan|rmb", "SEK": r"swedish kron(?:or|a)", "DKK": r"danish kron(?:er|e)",
              "NOK": r"norwegian kron(?:er|e)", "ZAR": r"rand", "BRL": r"reais", "THB": r"baht", "MYR": r"ringgit"}
_ISO += ["BRL", "THB", "MYR", "KRW"]


def detect_currency(text, hint_text=""):
    """Currency of the statements. Symbols and ISO codes on the statement pages decide; a bare '$' is USD unless the
    report itself (hint_text) says Australian / Canadian / ... dollars."""
    counts = {"USD": text.count("$"), "INR": text.count("\u20b9") + len(re.findall(r"\bRs\.?\s", text)),
              "EUR": text.count("\u20ac"), "GBP": text.count("\u00a3")}
    for code in _ISO:
        counts[code] = counts.get(code, 0) + 3 * len(re.findall(r"\b" + code + r"\b|\bM" + code + r"\b", text))
    # the unit line names the currency in words: "(Thousands of euros)", "Millions of yen", "in pounds sterling"
    low = text.lower()
    for code, words in _CUR_WORDS.items():
        counts[code] = counts.get(code, 0) + 5 * len(re.findall(
            r"(?:thousands?|millions?|billions?|amounts?|figures|expressed|stated|presented|reported|in)\s+(?:of\s+|in\s+)?(?:the\s+)?(?:"
            + words + r")\b", low))
    cur, n = max(counts.items(), key=lambda kv: kv[1])
    if n == 0:
        return None
    if cur == "USD" and not re.search(r"\bUS\$|\bUSD\b|U\.S\. dollar", text):
        blob = text + " " + hint_text
        hits = {c: len(re.findall(pat, blob)) for c, pat in _DOLLAR_HINTS.items()}
        us = len(re.findall(r"\bUS\$|\bUSD\b|U\.S\. dollar|United States|\bNASDAQ\b|\bNYSE\b|\bSEC\b|Form 10-K", blob))
        c2, h = max(hits.items(), key=lambda kv: kv[1])
        if h >= 2 and h > 2 * us:
            return c2
    return cur


def _collapse_repeats(ys):
    """[2025, 2024, 2025, 2024] -> [2025, 2024]: statements laid out side by side (assets | equity and liabilities) print the same header twice."""
    n = len(ys)
    for k in range(1, n // 2 + 1):
        if n % k == 0 and ys[:k] * (n // k) == ys:
            return ys[:k]
    return ys


def find_years(lines, modal_ncol=None):
    """Pick the header line (first 45 lines) carrying distinct 4-digit year columns, avoiding prose titles."""
    cands = []
    for idx, line in enumerate(lines[:45]):
        ys = _collapse_repeats([int(m.group()) for m in re.finditer(r"\b(?:19|20)\d{2}\b", line)])
        if not (1 <= len(ys) <= 5 and len(set(ys)) == len(ys)):
            continue
        prose = len(line.split()) > 12 or bool(re.search(r"\b(ended|compared|following|pursuant|table|summary)\b", line, re.I))
        match_modal = 1 if (modal_ncol and len(ys) == modal_ncol) else 0
        cands.append((0 if not prose else 1, -match_modal, -len(ys), idx, ys))
    if not cands:
        return []
    cands.sort(key=lambda t: t[:4])
    return cands[0][4]


# ---------- statement page finder ----------
STATEMENT_SIGNALS = {
    "balance": dict(
        title=["balance sheet", "statement of financial position", "statements of financial position",
               "statement of condition", "statement of financial condition", "statements of financial condition",
               "statement of assets and liabilities", "statement of net assets"],
        content=["total assets", "total current assets", "total liabilities", "total current liabilities",
                 "stockholders' equity", "shareholders' equity", "retained earnings", "accounts payable"]),
    "income": dict(
        title=["statement of operations", "statements of operations", "income statement", "statement of income",
               "statements of income", "statement of earnings", "statements of earnings",
               "statement of profit or loss", "statement of comprehensive income",
               "statements of comprehensive income", "statement of profit and loss", "statements of profit and loss",
               "statement of profit or loss", "profit and loss account", "profit and loss statement",
               "statement of comprehensive loss", "statements of comprehensive loss", "statement of financial performance",
               "statement of consolidated income", "income and expense", "statement of results",
               "statement of income and comprehensive", "statement of loss", "statements of loss"],
        content=["net income", "net sales", "revenue", "cost of", "gross profit", "operating income",
                 "income before", "earnings per share", "net earnings", "operating profit", "profit before",
                 "total income", "staff costs", "finance costs", "income tax", "profit for the"]),
}


def is_scanned(texts):
    empty = sum(1 for t in texts if len(t.strip()) < CFG["min_text_chars_per_page"])
    return len(texts) > 0 and empty / len(texts) > CFG["scanned_page_fraction"]


def top_lines(page, n=14):
    """First lines of a page in VISUAL order (some PDFs store the title last in the content stream)."""
    try:
        blocks = page.get_text("blocks", sort=True)
    except Exception:
        return []
    out = []
    for b in blocks:
        out.extend(l for l in str(b[4]).splitlines() if l.strip())
        if len(out) >= n:
            break
    return out[:n]


def has_title_line(lines, titles, max_lines=14):
    return bool(title_line(lines, titles, max_lines))


def title_line(lines, titles, max_lines=14):
    """The heading text when a heading line near the top IS the statement title ('Consolidated Balance Sheets',
    'UNITY SOFTWARE INC. CONSOLIDATED BALANCE SHEETS'), as opposed to prose such as 'The following table sets forth
    our consolidated statements of operations data' or a note that mentions 'the consolidated balance sheets'."""
    if isinstance(lines, str):
        lines = lines.splitlines()
    lines = [x for x in lines[:max_lines + 1]]
    # a title may wrap onto two lines ("Consolidated statement" / "of profit or loss"): also try adjacent pairs
    cands = [l.strip() for l in lines[:max_lines]] + \
            [(lines[i].strip() + " " + lines[i + 1].strip()) for i in range(min(len(lines) - 1, max_lines))]
    for l in cands:
        l = re.split(r"\s[|\u2013\u2014]\s", l)[0].strip()      # "Consolidated Balance Sheet | as at 31st March, 2026": the title is the part before the bar
        if l.endswith(":"):
            continue                                              # "Consolidated statements of income data:" introduces a table inside prose; it is not the statement
        low = re.sub(r"\s+", " ", l.lower())
        if not l or len(l) > 80 or not l[0].isupper() or l.endswith((".", ",", ";")) and len(l.split()) > 6:
            continue
        pos = [low.find(t) for t in titles if t in low]
        if pos and min(pos) <= 30 and len(l.split()) <= 10:
            return low
    return ""


def score_page(text, kind, top=None):
    sig, low = STATEMENT_SIGNALS[kind], re.sub(r"\s+", " ", text.lower())
    title_head = any(t in low[:900] for t in sig["title"])
    title_any = any(t in low for t in sig["title"])
    content = sum(1 for c in sig["content"] if c in low)
    # a page whose heading IS the statement title beats an MD&A page that merely mentions it
    tl = title_line(top if top else text, sig["title"])
    is_title = bool(tl)
    # a statement may start part-way down a page (an audit report ends above it): a heading line anywhere counts, less
    mid_title = (not is_title) and has_title_line(text.splitlines(), sig["title"], max_lines=400)
    title_pts = 12 if is_title else 8 if mid_title else 6 if title_head else 1 if title_any else 0
    # statement pages are dense with "label  number  number" rows; prose pages (notes, audit reports) are not
    n_amt = sum(1 for tok in text.split() if re.fullmatch(
        r"\(?[$€£]?\(?\d[\d,]*\.\d+\)?|\(?[$€£]?\(?\d{1,3}(?:,\d{3})+\)?|\(?\d{4,}\)?", tok))
    title_pts += min(8, n_amt // 6)
    head = " ".join(top if top else text.splitlines()[:8]).lower()
    # the parent company's own statements ("Parent Company income statement") are not the group's
    cons = "consolidated" in tl or "group" in tl
    penalty = 8 if re.search(r"parent company|parent-only|company only|separate financial statements|schedule i\b|"
                             r"condensed (?:balance sheet|financial information|statements?) of the (?:company|registrant)", head) \
        and not cons else 0
    # "Condensed consolidating" tables of parent / guarantor / non-guarantor columns (exhibits to a 10-K) repeat the
    # statements' headings and totals but are not the group's statements
    if re.search(r"parent/issuer|subsidiary guarantors|non-guarantors?|consolidating adjustments|condensed consolidating", low):
        penalty += 15
    if cons:
        title_pts += 3                                                    # the group's statement beats a lookalike
    if is_title and len(tl.split()) <= 6:
        title_pts += 2                                                    # a heading that is exactly the statement title beats one with extra words
    # a segment table ("Skilled Services | Standard Bearer | Eliminations | Consolidated") is a note on the statement, not the statement
    if re.search(r"\beliminations?\b", low) and re.search(r"\bsegments?\b", low):
        penalty += 8
    # multi-year summary tables ("Five-year summary", "Selected financial data") repeat the headline numbers but are
    # not the statements
    if re.search(r"five[- ]year|ten[- ]year|multi[- ]year|selected financial|financial summary|financial highlights|"
                 r"key figures|key financials|historical summary", head):
        penalty += 8
    # a table of contents lists "Income statement 102": many short integers, almost no real amounts
    amounts = sum(1 for tok in text.split() if re.fullmatch(r"\(?[$€£]?\(?\d[\d,]*\.\d+\)?|\(?[$€£]?\(?\d{1,3}(?:,\d{3})+\)?|\(?\d{4,}\)?", tok))
    if amounts < 10 or re.search(r"in this section|table of contents|\bcontents\b", head):
        penalty += 10
    return title_pts + content - penalty


def ranked_pages(texts, tops, kind, min_score=5):
    """Every page that could be this statement, best first: [(score, page_idx), ...]."""
    scored = []
    for i, t in enumerate(texts):
        n_num = sum(1 for tok in t.split() if parse_number(tok) is not None)
        if n_num < CFG["min_numeric_tokens"]:
            continue
        s = score_page(t, kind, tops[i] if tops else None)
        if s >= min_score:
            scored.append((s, i))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return scored


def page_basis(text, top=None):
    """'consolidated' / 'standalone' / None: which set of accounts a statement page belongs to, read from its heading."""
    head = re.sub(r"\s+", " ", (" ".join((top or [])[:10]) + " " + text[:1500]).lower())
    cons = re.search(r"consolidated (?:balance|statements? of|financial position|income|profit|accounts)", head)
    if re.search(r"\bstandalone\b|\bparent[- ]only\b|separate financial statements|\bcompany only\b|\bparent company\b", head) and not cons:
        return "standalone"
    return "consolidated" if cons else None


def find_statement_pages(texts, tops=None):
    """Return {'balance': [page_idx,...], 'income': [...]} (0-indexed, best first, max 2 each). Both statements are taken from the same set of
    accounts: when one is consolidated and the other standalone (an Indian report prints both sets), the pair is re-picked on the consolidated basis."""
    out, ranked = {}, {}
    for kind in ("balance", "income"):
        scored = ranked_pages(texts, tops, kind)
        ranked[kind] = scored
        if not scored:
            out[kind] = []
            continue
        best_s, best_i = scored[0]
        is_comp = lambda i: bool(tops) and any("comprehensive" in l.lower() for l in tops[i][:6])
        # a statement can span two pages, but a neighbouring "Statement of Comprehensive Income" is a different statement
        keep = [best_i] + [i for s, i in scored[1:] if s >= 0.6 * best_s and abs(i - best_i) <= 2
                           and not (is_comp(i) and not is_comp(best_i))][:1]
        out[kind] = sorted(set(keep) | set(_continuation_pages(kind, keep, texts, tops)))
    if out.get("balance") and out.get("income"):
        basis = lambda i: page_basis(texts[i], tops[i] if tops else None)
        bb, bi = basis(out["balance"][0]), basis(out["income"][0])
        if bb and bi and bb != bi:
            want = "consolidated"
            for kind, cur in (("balance", bb), ("income", bi)):
                if cur == want or not ranked[kind]:
                    continue
                top_s = ranked[kind][0][0]
                alt = [(s, i) for s, i in ranked[kind] if basis(i) == want and s >= 0.5 * top_s]
                if alt:
                    j = alt[0][1]
                    out[kind] = sorted({j} | set(_continuation_pages(kind, [j], texts, tops)))
    return out


def _stmt_complete(kind, text):
    """Does this text hold the END of the statement (the totals a statement closes with)? Judged by which canonical
    line items appear as row labels."""
    found = set()
    for l in text.splitlines():
        l = l.strip()
        if 3 <= len(l) <= 120 and (kind == "income" or norm_label(l).startswith("total")):   # not the heading "Liabilities and equity"
            m = match_label(l, kind)
            if m:
                found.add(m[0])
    if kind == "balance":
        return "total_assets" in found and bool(found & {"total_liabilities_and_equity", "total_equity"})
    return "net_income" in found


def _continuation_pages(kind, keep, texts, tops):
    """A statement that runs onto the next page ('CONSOLIDATED BALANCE SHEETS (CONTINUED)', equity section on
    the following page): when the chosen page(s) do not close the statement, add the next page(s) until it does,
    as long as they are number-heavy and do not open a different statement."""
    if not keep or _stmt_complete(kind, " ".join(texts[i] for i in keep)):
        return []
    other = STATEMENT_SIGNALS["income" if kind == "balance" else "balance"]["title"] + \
        ["cash flow", "changes in equity", "changes in stockholders", "changes in shareholders"]
    added, text, last = [], " ".join(texts[i] for i in keep), max(keep)
    for j in range(last + 1, min(last + 3, len(texts))):
        t = texts[j]
        if sum(1 for tok in t.split() if parse_number(tok) is not None) < CFG["min_numeric_tokens"]:
            break
        if tops and has_title_line(tops[j], other):
            break
        added.append(j)
        text += " " + t
        if _stmt_complete(kind, text):
            return added
    return []


# ---------- canonical line items ----------
# (statement it lives on, synonyms in priority order: earlier = preferred when several rows match)
FIELDS = {
    "revenue": ("income", ["total revenues", "total revenue", "total net revenues", "total net revenue",
                           "net revenues", "net revenue", "total net sales", "net sales", "revenues", "revenue",
                           "revenue from operations", "sales", "turnover",
                           "revenue from contracts with customers", "revenue from contract with customers",
                           "revenue from customers", "sales revenue", "operating revenue", "operating revenues",
                           "total operating revenue", "total operating revenues",
                           "total investment income", "investment income", "investment income from ordinary activities",
                           "net operating revenues", "net operating revenue", "total net operating revenues",
                           "insurance revenue", "total insurance revenue", "revenues and other income",
                           "total revenues and other income", "ordinary income", "total income"]),
    "cogs": ("income", ["total cost of revenue", "total cost of revenues", "cost of revenues", "cost of revenue",
                        "cost of goods sold", "cost of sales", "total cost of sales", "cost of products sold",
                        "cost of goods and services sold"]),
    "gross_profit": ("income", ["gross profit", "gross margin", "gross income"]),
    # operating-expense lines: these are what the MD&A actually explains, so they get their own movements
    "sales_marketing": ("income", ["sales and marketing", "selling and marketing", "marketing and sales",
                                   "sales marketing", "marketing and advertising", "advertising and marketing",
                                   "selling and distribution", "marketing and advertising expense"]),
    "research_development": ("income", ["research and development", "research development",
                                         "technology and development", "product development"]),
    "general_admin": ("income", ["general and administrative", "general administrative"]),
    "sga": ("income", ["selling general and administrative", "selling general and administrative expenses",
                       "selling general administrative", "selling informational and administrative",
                       "selling informational and administrative expenses",
                       "selling and administrative", "selling and administrative expenses",
                       "sales and administrative", "sales and administration", "selling and administration",
                       "sales general and administrative", "sales general and administrative expenses", "sales general administrative"]),
    "operating_income": ("income", ["operating income", "income from operations", "operating profit",
                                    "operating loss", "loss from operations", "profit from operations",
                                    "earnings from operations", "income loss from operations",
                                    "operating income loss", "loss income from operations", "operating profit loss",
                                    "operating result", "result from operations", "profit loss from operations",
                                    "profit from operating activities", "profit loss from operating activities",
                                    "operating profit before", "operating earnings"]),
    # not shown as movements: used only to approximate EBIT for the Altman Z'' when a report has no operating-income line
    "pretax_income": ("income", ["income before income taxes", "income before income tax", "income before taxes",
                                 "income loss before income taxes", "loss before income taxes", "loss before income tax",
                                 "profit before tax", "profit before income tax", "profit before taxation",
                                 "loss before tax", "loss before taxation", "profit loss before tax",
                                 "earnings before income taxes", "income before provision for income taxes",
                                 "income before income tax expense", "profit before income taxes",
                                 "income loss before income tax expense", "profit loss before income tax",
                                 "income from continuing operations before income tax expense",
                                 "income from continuing operations before income taxes",
                                 "income loss from continuing operations before income taxes",
                                 "loss from continuing operations before income taxes",
                                 "earnings from continuing operations before income taxes",
                                 "profit from continuing operations before tax",
                                 "income before income taxes and equity in earnings", "income before taxes on income"]),
    "interest_expense": ("income", ["interest expense", "interest expense net", "net interest expense", "finance costs",
                                    "finance expense", "finance expenses", "interest and finance costs", "interest costs",
                                    "financial expenses on debt", "interest expense and other financial costs",
                                    "interest expenses", "financial expenses", "financial costs", "finance cost", "net finance costs",
                                    "net financial expenses", "interest and other financial expenses"]),
    "net_income": ("income", ["net income", "net earnings", "net loss", "net profit", "profit for the year",
                              "profit for the period", "loss for the year", "loss for the period",
                              "profit after tax", "loss after tax", "profit after income tax", "loss after income tax",
                              "profit after taxation", "loss after taxation", "net profit after tax",
                              "net loss after tax", "net income loss", "net profit loss", "profit loss for the year",
                              "profit for the financial year", "loss for the financial year",
                              "net income for the year", "net loss for the year", "net earnings for the year"]),
    "cash": ("balance", ["cash and cash equivalents", "cash and cash equivalent", "cash and equivalents", "cash cash equivalents",
                         "cash and bank balances", "cash and bank", "cash at bank and in hand", "cash in hand and at bank", "cash"]),
    "total_current_assets": ("balance", ["total current assets", "current assets"]),
    "total_assets": ("balance", ["total assets"]),
    "total_current_liabilities": ("balance", ["total current liabilities", "current liabilities"]),
    "total_liabilities": ("balance", ["total liabilities"]),
    "total_liabilities_and_equity": ("balance", [
        "total liabilities and stockholders equity", "total liabilities and shareholders equity",
        "total liabilities and equity", "total liabilities equity", "total equity and liabilities",
        "total liabilities and stockholders deficit", "total liabilities and shareholders deficit"]),
    "total_equity": ("balance", ["total equity", "total stockholders equity", "total shareholders equity",
                                 "total stockholders deficit", "total shareholders deficit"]),
    "retained_earnings": ("balance", ["retained earnings", "total retained earnings", "accumulated deficit", "accumulated gains",
                                      "accumulated losses", "accumulated profits", "accumulated earnings",
                                      "profit and loss account", "profit and loss reserve", "retained profits",
                                      "retained deficit", "retained earnings deficit", "accumulated income", "undistributed earnings"]),
    # mezzanine item that sits between liabilities and equity: assets = TL + redeemable NCI + TE
    "redeemable_nci": ("balance", ["redeemable noncontrolling interests", "redeemable noncontrolling interest",
                                   "redeemable non controlling interests", "redeemable non controlling interest",
                                   "temporary equity", "mezzanine equity"]),
}
# weaker, prefix-style matches (rank 100) used only if nothing better exists
PREFIX_FALLBACK = {
    "net_income": ["net income attributable to", "net earnings attributable to", "profit attributable to",
                   "loss attributable to", "profit for the year attributable to", "profit for the period attributable to"],
    "interest_expense": ["interest expense", "interest and debt expense", "finance costs"],
    "total_equity": ["total stockholders equity", "total shareholders equity", "attributable to equity holders of",
                     "equity attributable to owners of", "equity attributable to shareholders of",
                     "equity attributable to equity holders", "equity attributable to the owners of"],
}
EXCLUDE = ["per share", "per common share", "percent", "margin", "noncontrolling", "non controlling",
           "minority", "discontinued", "comprehensive", "before", "adjusted"]

FIELD_LABELS = {
    "revenue": "Revenue", "cogs": "Cost of sales", "gross_profit": "Gross profit",
    "sales_marketing": "Sales & marketing", "research_development": "Research & development",
    "general_admin": "General & administrative", "sga": "SG&A",
    "operating_income": "Operating income", "net_income": "Net income", "cash": "Cash & equivalents",
    "total_current_assets": "Current assets", "total_assets": "Total assets",
    "total_current_liabilities": "Current liabilities", "total_liabilities": "Total liabilities",
    "total_liabilities_and_equity": "Total liabilities & equity", "total_equity": "Total equity",
    "retained_earnings": "Retained earnings", "redeemable_nci": "Redeemable NCI",
    "pretax_income": "Pre-tax income", "interest_expense": "Interest expense",
}
REQUIRED = ["revenue", "net_income", "total_assets", "total_liabilities", "total_equity",
            "total_current_assets", "total_current_liabilities"]


def norm_label(s):
    s = s.lower().replace("&", " and ")
    s = re.sub(r"\(.*?\)", " ", s)                       # drop "(loss)", "(deficit)", "(1)"
    s = re.sub(r"\([^)]*$", " ", s)                       # a note reference cut by the line break: "Cash and cash equivalents (Notes 1 and"
    s = re.sub(r"\bconsolidated\b|\band subsidiaries\b", " ", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_SYN = {}   # normalised synonym -> (field, rank, statement)
for _f, (_stmt, _syns) in FIELDS.items():
    for _rank, _s in enumerate(_syns):
        _SYN.setdefault(norm_label(_s), (_f, _rank, _stmt))
_SYN_KEYS = list(_SYN.keys())
_QUALIFIERS = {"non", "noncurrent", "net", "other", "deferred", "gross", "contract", "long", "short", "term", "financial",
               "operating", "lease", "restricted", "held", "sale"}
_OPEX_FIELDS = {"sales_marketing", "research_development", "general_admin", "sga"}


def match_label(label, statement):
    """Map a raw row label to (field, rank) for the given statement ('balance'/'income'), or None."""
    n = norm_label(label)
    if not n:
        return None
    if n in _SYN and _SYN[n][2] == statement:       # an exact synonym wins over the EXCLUDE words
        return _SYN[n][0], _SYN[n][1]
    # one line serving two statements: "Net loss and comprehensive loss", "Profit/(loss) and total comprehensive loss
    # for the year" - this IS the net result (rank below a plain "net income" row if both exist)
    if statement == "income" and "comprehensive" in n and "other comprehensive" not in n and "before" not in n \
            and "per share" not in n and re.match(r"(net )?(income|earnings|profit|loss)\b", n):
        return "net_income", 60
    # mezzanine items sitting between liabilities and equity ("Series A redeemable convertible preferred stock ...")
    if statement == "balance" and re.match(
            r"^(series [a-z0-9 ]{1,12} )?(convertible and |convertible )?redeemable( convertible)? "
            r"(preferred|noncontrolling|non controlling|common|ordinary|stock|shares|interests?)\b", n):
        return "redeemable_nci", 30
    if any(x in n for x in EXCLUDE):
        return None
    # "Loss after income tax for the year", "Profit for the financial year", "Net loss after tax"...
    if statement == "income" and re.match(
            r"^(net )?(profit|loss|income|earnings)( and loss)?( after (income )?tax(ation)?)?( for the (financial |fiscal )?(year|period))?$", n):
        return "net_income", 20
    # long-winded balance-sheet totals: "Total liabilities, convertible preferred stock and stockholders' equity"
    if statement == "balance" and n.startswith("total liabilities") and " and " in n and n.endswith(("equity", "deficit")):
        return "total_liabilities_and_equity", 60
    # operating-expense rows are often worded "... expenses" / "... costs" ("Research and development expenses")
    base = re.sub(r" (expenses|expense|costs|cost)$", "", n)
    if base != n and base in _SYN and _SYN[base][2] == statement and _SYN[base][0] in _OPEX_FIELDS:
        return _SYN[base][0], _SYN[base][1]
    hit = process.extractOne(n, _SYN_KEYS, scorer=fuzz.ratio, score_cutoff=92)
    if hit and _SYN[hit[0]][2] == statement:
        # a fuzzy hit must not turn a "non-current" total into a "current" one (or "net"/"other"/"deferred" ones into
        # the plain total): the words that differ may only be spelling, never one of these qualifiers
        diff = set(n.replace("noncurrent", "non current").split()) ^ set(hit[0].split())
        if not diff & _QUALIFIERS:
            return _SYN[hit[0]][0], _SYN[hit[0]][1]
    for f, prefixes in PREFIX_FALLBACK.items():
        if FIELDS[f][0] == statement and any(n.startswith(p) for p in prefixes):
            return f, 100
    return None


# ---------- table extraction strategies: Camelot -> pdfplumber tables -> text lines ----------
def _rows_from_cells(cell_rows, pno):
    out = []
    for cells in cell_rows:
        line = " ".join(str(c).replace("\n", " ").strip() for c in cells if c is not None and str(c).strip())
        r = parse_line(line, pno)
        if r:
            out.append(r)
    return out


def rows_camelot(flavor):
    def _fn(pdf_path, plpage, pno):
        tables = camelot.read_pdf(pdf_path, pages=str(pno + 1), flavor=flavor)
        rows = []
        for t in tables:
            rows += _rows_from_cells(t.df.values.tolist(), pno)
        return rows
    return _fn


def rows_pdfplumber_tables(pdf_path, plpage, pno):
    rows = []
    for tbl in plpage.extract_tables():
        rows += _rows_from_cells(tbl, pno)
    return rows


def _numbers_only(line):
    toks = fix_parens(line.replace("\xa0", " ")).split()
    if not toks or not all(is_cur(t) or parse_number(t) is not None for t in toks):
        return False
    nums = [t for t in toks if not is_cur(t)]
    if all(re.fullmatch(r"(?:19|20)\d{2}", t) for t in nums):          # a header of years
        return False
    return len(nums) >= 2 or (len(nums) == 1 and len(nums[0]) > 3)     # not a lone page / note number


def join_split_labels(lines):
    """A long label wraps onto two lines and the numbers sit on the second ("Profit/(loss) and total comprehensive
    loss for" / "the year 169,534 (558,898)"). Join a number-less line with the next line when that one starts in
    lower case, which a new row label normally does not."""
    out = []
    for ln in lines:
        s = ln.strip()
        if out and _numbers_only(s):
            # values on a line of their own under a wrapped, number-less label (multi-line caption of a balance-sheet
            # line such as "Series A redeemable convertible preferred stock ... as of December 31, 2024 and 2023")
            k, parts = len(out), []
            while k > 0 and len(parts) < 3:
                prev = out[k - 1]
                if parse_line(prev, 0) is not None or _numbers_only(prev) or prev.rstrip().endswith(":"):
                    break
                parts.insert(0, prev.strip())
                k -= 1
            if parts and sum(len(p.split()) for p in parts) >= 6:
                out[k:] = [" ".join(parts) + " " + s]
                continue
        if out and s[:1].islower() and out[-1] is not None:
            prev = out[-1]
            if prev and parse_line(prev, 0) is None and not prev.rstrip().endswith((":", ".")) \
                    and len(prev.split()) >= 2 and not re.search(r"\d", prev[-6:]):
                out[-1] = prev.rstrip() + " " + s
                continue
        out.append(ln)
    return out


_MAJOR_RX = re.compile(r"^(?:non ?current|current) (?:assets|liabilities)$|^(?:total )?equity$")


def label_unlabelled_subtotals(lines):
    """UK/IFRS and Indian statements print subtotals with no caption: the line of numbers under 'Current assets' is simply the
    sum of the rows above it. When a number-only line equals the column sums of the rows since the last heading, name
    it 'Total <heading>' ('Total current assets', 'Total equity'). Only sums that reconcile are labelled.
    Two runs are kept: since the last heading of any kind, and since the last MAJOR heading (current / non-current assets or liabilities, equity),
    because a minor heading ('Financial assets') sits inside the block that the subtotal closes. A labelled row that equals the sum of the rows
    before it ('Equity attributable to owners') is a subtotal itself and replaces them, so it is not counted twice."""
    out, heading, run, major, mrun = [], "", [], "", []
    subs, totals = [], {}          # current / non-current subtotals seen; totals already named ("assets", "liabilities")
    close = lambda a, b: all(abs(x - y) <= max(1.0, 0.0005 * abs(y)) for x, y in zip(a, b))

    def colsums(rows, k):
        got = [r.values[-k:] for r in rows if len(r.values) >= k]
        return got, ([sum(c) for c in zip(*got)] if got else [])

    def absorb(lst, r):
        """A labelled row equal to the sum of the rows before it is their subtotal: it takes their place."""
        for k in range(min(len(r.values), 3), 0, -1):
            got, sums = colsums(lst, k)
            if len(got) >= 2 and close(r.values[-k:], sums):
                return [r]
        return lst + [r]

    for ln in lines:
        s = ln.strip()
        if _numbers_only(s):
            vals = [parse_number(t) for t in fix_parens(s.replace("\xa0", " ")).split() if not is_cur(t)]
            k = len(vals)
            # IFRS layouts print "Current assets 7,116 / Non-current assets 6,449" and then the bare total 13,565;
            # the same bare figure closes the equity-and-liabilities side
            two = [(n, v[-k:]) for n, v in subs if len(v) >= k]
            named = None
            if len(two) >= 2 and two[-1][0] == two[-2][0] and close([a + b for a, b in zip(two[-1][1], two[-2][1])], vals):
                named = "Total " + two[-1][0]
                totals[two[-1][0]] = vals
                subs = [x for x in subs if x[0] != two[-1][0]]
            elif "assets" in totals and "liabilities" in totals and close(vals, totals["assets"][-k:]):
                named = "Total liabilities and equity"
            if named:
                out.append(f"{named} {s}")
                run, mrun = [], []
                continue
            rows, sums = colsums(run, k)
            if heading and len(rows) >= 2 and close(vals, sums):
                out.append(f"Total {heading} {s}")
                run = []
                if major:
                    mrun = []
                continue
            mrows, msums = colsums(mrun, k)
            if major and len(mrows) >= 2 and close(vals, msums):
                out.append(f"Total {major} {s}")
                run, mrun = [], []
                continue
            out.append(ln)
            continue
        r = parse_line(s, 0)
        if r is not None:
            m_sub = re.fullmatch(r"(?:total )?(?:non ?current|current) (assets|liabilities)", norm_label(r.label))
            if m_sub:
                subs.append((m_sub.group(1), r.values))
        if r is None:
            if s and len(s.split()) <= 6 and not s.rstrip().endswith(".") and re.search(r"[A-Za-z]{3}", s):
                heading, run = re.sub(r"\s*\(continued\)|:", "", s, flags=re.I).strip().lower(), []
                h = re.sub(r"^(?:[ivx]+|[a-d]|\d+)[.)]\s+", "", heading)               # "I. Assets", "(a) ..."
                h = re.sub(r"[^a-z ]", " ", h)
                h = re.sub(r"\s+", " ", h).strip()
                if _MAJOR_RX.match(h):
                    major, mrun = h.replace("non current", "non-current"), []
        elif norm_label(r.label).startswith("total"):
            run = []
            if re.match(r"^total (?:non ?current |current )?(?:assets|liabilities|equity)$", norm_label(r.label)):
                mrun = []                                  # the block's own total closes it; "(a) Total outstanding dues of ..." is only a line inside it
            else:
                mrun = absorb(mrun, r)
        else:
            run = absorb(run, r)
            mrun = absorb(mrun, r)
        out.append(ln)
    return out


def rows_text_lines(pdf_path, plpage, pno):
    lines = label_unlabelled_subtotals(join_split_labels((plpage.extract_text() or "").splitlines()))
    return [r for r in (parse_line(l, pno) for l in lines) if r]


def _cluster_word_lines(words):
    words = sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    lines, cur, cur_y = [], [], None
    for w in words:
        yc = (w[1] + w[3]) / 2
        if cur_y is not None and abs(yc - cur_y) > 3:
            lines.append(cur)
            cur, cur_y = [], None
        cur.append(w)
        cur_y = yc if cur_y is None else (cur_y * (len(cur) - 1) + yc) / len(cur)
    if cur:
        lines.append(cur)
    return [sorted(ln, key=lambda w: w[0]) for ln in lines]


def rows_pymupdf_lines(pdf_path, plpage, pno, words=None):
    """Independent of pdfplumber: rebuild text lines from PyMuPDF word boxes (cluster by vertical position).
    An extra, differently-built voter so that a single misbehaving method can be outvoted."""
    if words is None:
        words = pymupdf.open(pdf_path)[pno].get_text("words")
    lines = _cluster_word_lines(words)
    rows = []
    texts_ = label_unlabelled_subtotals(
        join_split_labels([" ".join(w[4] for w in ln) for ln in lines]))
    for t in texts_:
        r = parse_line(t, pno)
        if r:
            rows.append(r)
    return rows


def find_gutter(words, width):
    """x position of a vertical gutter when the page is laid out in two columns of statement lines (assets on the
    left, equity and liabilities on the right), else None. Needs words from both halves to include numbers, and
    label words in the right half, with (almost) nothing straddling the gap."""
    if not words or not width:
        return None
    runs, cur = [], []                    # runs of consecutive x positions that (almost) no word straddles
    for g in range(int(width * 0.25), int(width * 0.75), 2):
        if sum(1 for w in words if w[0] < g < w[2]) <= 3:
            cur.append(g)
        elif cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    for run in sorted(runs, key=len, reverse=True)[:8]:      # the widest empty band that splits the page into two statements
        if len(run) * 2 < 10:
            break
        g = run[len(run) // 2]
        right = [w for w in words if w[0] >= g]
        left = [w for w in words if w[2] <= g]
        rl = sum(1 for w in right if re.search(r"[A-Za-z]{3}", w[4]) and parse_number(w[4]) is None)
        ln = sum(1 for w in left if parse_number(w[4]) is not None)
        rn = sum(1 for w in right if parse_number(w[4]) is not None)
        edge = [w for w in words if run[-1] <= w[0] <= run[-1] + 16]       # what starts right after the band?
        edge_lab = sum(1 for w in edge if re.search(r"[A-Za-z]{3}", w[4]) and parse_number(w[4]) is None)
        edge_num = sum(1 for w in edge if parse_number(w[4]) is not None)
        if rl >= 15 and ln >= 6 and rn >= 6 and edge_lab >= 8 and edge_lab > edge_num:
            return g
    return None


def _cluster_lines(words):
    return [" ".join(w[4] for w in ln) for ln in _cluster_word_lines(words)]


def _header_year_xs(word_lines, years):
    """Locate x-centers for each year column in `years` from the header line."""
    if not years or len(years) < 2:
        return None
    want = [str(y) for y in years]
    for idx, ln in enumerate(word_lines[:45]):
        ytoks = []
        for w in ln:
            s = re.sub(r"[^\d]", "", w[4])
            if re.fullmatch(r"(?:19|20)\d{2}", s) and s in want:
                ytoks.append((s, (w[0] + w[2]) / 2.0))
        if [y for y, _ in ytoks[:len(want)]] == want:
            return idx, [x for _, x in ytoks[:len(want)]]
    return None


def rows_pymupdf_aligned(words, pno, years, gutter=None):
    """Geometry-based voter: align numbers directly under each fiscal-year header column by x-coordinate,
    ignoring Note columns on the left and Change / % columns on the right."""
    if gutter is not None or not words or not years or len(years) < 2:
        return []
    wlines = _cluster_word_lines(words)
    hdr = _header_year_xs(wlines, years)
    if not hdr:
        return []
    hdr_idx, col_xs = hdr
    gaps = [abs(b - a) for a, b in zip(col_xs, col_xs[1:]) if abs(b - a) > 5]
    if not gaps:
        return []
    tol = max(24.0, min(gaps) * 0.48)
    first_col_left = min(col_xs) - tol
    last_col_right = max(col_xs) + tol
    rows = []
    for ln in wlines[hdr_idx + 1:]:
        label_parts = []
        cols = {}
        for idx_w, w in enumerate(ln):
            xc = (w[0] + w[2]) / 2.0
            tok = w[4].strip()
            if not tok or is_cur(tok) or tok == "%":
                continue
            if xc < first_col_left:
                label_parts.append(tok)
                continue
            if xc > last_col_right or tok.endswith("%"):
                continue
            if idx_w + 1 < len(ln) and ln[idx_w + 1][4].strip() == "%":
                continue
            best_j = min(range(len(col_xs)), key=lambda j: abs(xc - col_xs[j]))
            if abs(xc - col_xs[best_j]) <= tol:
                v = parse_number(tok)
                if v is not None and best_j not in cols:
                    cols[best_j] = v
        if len(cols) != len(col_xs):
            continue
        label = " ".join(label_parts).strip(" .:·$,")
        label = re.sub(r"\.{2,}.*$", "", label).strip()
        label = re.sub(r"\s*\(\d\)\s*$", "", label)
        label = re.sub(r"(?<=[a-z]{3})\d$", "", label)
        if re.search(r"[A-Za-z]{3}", label):
            rows.append(Row(label, [cols[j] for j in range(len(col_xs))], pno))
    return rows


def rows_pymupdf_columns(pdf_path, plpage, pno, words=None, gutter=None, width=None):
    """Side-by-side layout: read the left and the right half of the page as two separate statements."""
    if words is None or width is None:
        page = pymupdf.open(pdf_path)[pno]
        words = page.get_text("words")
        width = page.rect.width
    g = gutter if gutter is not None else find_gutter(words, width)
    if g is None:
        return []
    rows = []
    for half in ([w for w in words if w[2] <= g + 1], [w for w in words if w[0] >= g - 1]):
        for t in label_unlabelled_subtotals(join_split_labels(_cluster_lines(half))):
            r = parse_line(t, pno)
            if r:
                rows.append(r)
    return rows


def rows_text_columns(pdf_path, plpage, pno, words=None, gutter=None, width=None):
    """Same idea through pdfplumber's text engine (an independent second vote for two-column pages)."""
    if gutter is None:
        if words is None or width is None:
            page = pymupdf.open(pdf_path)[pno]
            words = page.get_text("words")
            width = page.rect.width
        gutter = find_gutter(words, width)
    if gutter is None:
        return []
    rows = []
    W, H = plpage.width, plpage.height
    for box in ((0, 0, gutter, H), (gutter, 0, W, H)):
        txt = plpage.crop(box).extract_text() or ""
        for t in label_unlabelled_subtotals(join_split_labels(txt.splitlines())):
            r = parse_line(t, pno)
            if r:
                rows.append(r)
    return rows


STRATEGIES = []
if HAVE_CAMELOT:
    STRATEGIES += [("camelot-lattice", rows_camelot("lattice")), ("camelot-stream", rows_camelot("stream"))]
STRATEGIES += [("pdfplumber-tables", rows_pdfplumber_tables), ("text-lines", rows_text_lines),
               ("pymupdf-lines", rows_pymupdf_lines), ("text-columns", rows_text_columns),
               ("pymupdf-columns", rows_pymupdf_columns)]


def all_strategy_rows(pdf_path, plpage, pno, doc=None, years=None):
    """Run every strategy (Camelot first, then pdfplumber tables, then text/geometry lines). Caches PyMuPDF page
    words and gutter detection once per page."""
    pm_doc = doc or pymupdf.open(pdf_path)
    pm_page = pm_doc[pno]
    words = pm_page.get_text("words")
    width = pm_page.rect.width
    gutter = find_gutter(words, width)
    has_grid = None
    out = []
    aligned = rows_pymupdf_aligned(words, pno, years or [], gutter) if years else []
    if aligned:
        out.append(("pymupdf-aligned", aligned))
    for name, fn in STRATEGIES:
        try:
            if name == "camelot-lattice":
                if has_grid is None:
                    try:
                        has_grid = len(pm_page.get_drawings()) >= 4
                    except Exception:
                        has_grid = True
                if not has_grid:
                    out.append((name, []))
                    continue
            if name == "pymupdf-lines":
                rows = rows_pymupdf_lines(pdf_path, plpage, pno, words=words)
            elif name == "pymupdf-columns":
                rows = rows_pymupdf_columns(pdf_path, plpage, pno, words=words, gutter=gutter, width=width)
            elif name == "text-columns":
                rows = rows_text_columns(pdf_path, plpage, pno, words=words, gutter=gutter, width=width)
            else:
                rows = fn(pdf_path, plpage, pno)
        except Exception:
            rows = []
        out.append((name, rows))
    return out


# ---------- assemble, derive, validate ----------
def extract_financials(pdf_path, force_pages=None):
    """Returns dict(fin, prov, flags, warnings, pages, scale, currency). fin[field][year] is in absolute units."""
    doc = pymupdf.open(pdf_path)
    texts = [p.get_text() for p in doc]
    if is_scanned(texts):
        raise NotImplementedError(
            "This PDF has no text layer (scanned). The PaddleOCR branch is the next module to build; "
            "this notebook handles digital PDFs.")
    tops = [top_lines(p) for p in doc]
    pages = dict(force_pages) if force_pages else find_statement_pages(texts, tops)
    warnings = []
    for kind in ("balance", "income"):
        if not pages.get(kind):
            warnings.append(f"No {kind} statement page found - pass force_pages={{'{kind}': [page_index]}}.")

    collected = []   # (kind, pno, [(strategy, rows), ...], header_years, lines)
    page_text = {}   # pno -> row-wise page text (label and numbers on one line), for the gap filler
    with pdfplumber.open(pdf_path) as pl:
        for kind in ("balance", "income"):
            for pno in pages.get(kind, []):
                plpage = pl.pages[pno]
                lines = (plpage.extract_text() or "").splitlines() or texts[pno].splitlines()
                yrs = find_years(lines)
                strat_rows = all_strategy_rows(pdf_path, plpage, pno, doc=doc, years=yrs)
                collected.append((kind, pno, strat_rows, yrs, lines))
                page_text[pno] = "\n".join(lines)

        # Safety net for the page finder: a page chosen as "the income statement" that holds almost none of its line
        # items (a tax note that mentions the title) is replaced by the best-ranked page that does.
        def hits(kind, rows_by_strategy):
            return len({m[0] for _, rows in rows_by_strategy for r in rows
                        for m in [match_label(r.label, kind)] if m})
        if not force_pages:
            for kind in ("balance", "income"):
                mine = [c for c in collected if c[0] == kind]
                have = len({m[0] for _, _, sr, _, _ in mine for _, rows in sr for r in rows
                            for m in [match_label(r.label, kind)] if m})
                if have >= 3:
                    continue
                used = set(pages.get(kind, []))
                for _, i in [x for x in ranked_pages(texts, tops, kind, min_score=3) if x[1] not in used][:8]:
                    lines = (pl.pages[i].extract_text() or "").splitlines() or texts[i].splitlines()
                    yrs = find_years(lines)
                    sr = all_strategy_rows(pdf_path, pl.pages[i], i, doc=doc, years=yrs)
                    if hits(kind, sr) >= max(4, have + 2):
                        collected = [c for c in collected if c[0] != kind]
                        collected.append((kind, i, sr, yrs, lines))
                        page_text[i] = "\n".join(lines)
                        pages[kind] = [i]
                        warnings.append(f"The {kind} statement page the finder first chose held too few line items; "
                                        f"used page {i + 1} instead - confirm.")
                        break

    bases = {k: page_basis(texts[pages[k][0]], tops[pages[k][0]]) for k in ("balance", "income") if pages.get(k)}
    if bases.get("balance") and bases.get("income") and bases["balance"] != bases["income"]:
        warnings.append(f"The balance sheet is from the {bases['balance']} accounts but the income statement from the {bases['income']} accounts - "
                        f"mixing them gives wrong ratios; use force_pages to pick one set.")
    hint_votes = Counter(max(ys) for _, _, _, ys, _ in collected if ys)
    year_hint = hint_votes.most_common(1)[0][0] if hint_votes else None
    page_scale = {pno: detect_scale(texts[pno]) for _, pno, *_ in collected}
    doc_scale = next((s for s in page_scale.values() if s), None)
    if doc_scale is None and collected:
        warnings.append("No unit statement ('in thousands/millions/crores') found on the statement pages; assuming figures are in whole units - "
                        "check this against the PDF, a wrong unit changes every amount, the revenue tier and the benchmark.")
    currency = detect_currency(" ".join(texts[p] for _, p, *_ in collected),
                               " ".join(texts[:12])) if collected else None

    best, disagreements, order = {}, [], 0
    page_rows = []
    for kind, pno, strat_rows, years, lines in collected:
        all_rows = [r for _, rows in strat_rows for r in rows]
        modal = Counter(len([v for idx, v in enumerate(r.values) if idx not in set(r.pct_cols)]) for r in all_rows).most_common(1)
        if len(years) >= 2 and modal and len(years) != modal[0][0]:
            alt_years = find_years(lines, modal_ncol=modal[0][0])
            if alt_years and len(alt_years) == modal[0][0]:
                years = alt_years
        inferred = False
        if len(years) >= 2:
            ncol = len(years)
        else:
            ncol = min(max(modal[0][0] if modal else 1, 1), 3)
            if ncol == 3 and re.search(r"\bnote\b", texts[pno][:2500], re.I):
                ncol = 2                                    # "Note | 2025 | 2024": the first number of each row is the note reference, not a year column
            base = years[0] if years else year_hint
            years = [base - i for i in range(ncol)] if base else list(range(ncol))
            inferred = True
            warnings.append(f"Page {pno + 1}: year columns inferred - confirm the column order.")
        scale = page_scale.get(pno) or doc_scale or 1
        pct_page = has_percent_columns(texts[pno])
        change_page = has_change_columns(texts[pno])
        if pct_page:
            msg = f"Page {pno + 1}: a '% of total' column sits beside the amounts; percentages ignored."
            if msg not in warnings:
                warnings.append(msg)

        cands = defaultdict(list)            # field -> candidate rows from every strategy on this page
        prow = []                            # every row of the page (matched or not), kept for gap filling
        for s_idx, (name, rows) in enumerate(strat_rows):
            for r in rows:
                _pv = strip_percent_columns(r.values, ncol, pct_page, r.pct_cols, change_page)
                if r.label and len(_pv) >= ncol:
                    prow.append(dict(label=r.label, vals=list(_pv[-ncol:]), method=name))
                m = match_label(r.label, kind)
                if not m:
                    continue
                vals = strip_percent_columns(r.values, ncol, pct_page, r.pct_cols, change_page)
                if len(vals) < ncol:
                    msg = f"Page {pno + 1}: '{r.label}' has fewer numbers than year columns - skipped."
                    if msg not in warnings:
                        warnings.append(msg)
                    continue
                order += 1
                cands[m[0]].append(dict(key=(m[1], s_idx, order), label=r.label, vals=vals[-ncol:], method=name))

        page_rows.append(dict(kind=kind, page=pno + 1, years=list(years), scale=scale, rows=prow,
                              text=page_text.get(pno) or texts[pno]))
        vec = lambda c: tuple(round(v, 2) for v in c["vals"])
        for field, cl in cands.items():
            cl.sort(key=lambda c: c["key"])  # best synonym first, then Camelot > pdfplumber tables > text lines
            top = cl[0]
            # One vote per extraction method, on the same row label. Methods that agree outvote one that doesn't
            # (Camelot can read table columns in the wrong order; a single method must not be trusted blindly).
            by_method = {}
            for c in cl:
                if norm_label(c["label"]) == norm_label(top["label"]):
                    by_method.setdefault(c["method"], c)
            ranked = Counter(vec(c) for c in by_method.values()).most_common()
            chosen, clash_detail = top, []
            if len(ranked) > 1 and ranked[0][1] >= 2 and ranked[0][1] > ranked[1][1]:
                chosen = next(c for c in by_method.values() if vec(c) == ranked[0][0])   # best-priority method in the majority
                dissent = sorted(m for m, c in by_method.items() if vec(c) != ranked[0][0])
                msg = (f"Page {pno + 1}: '{chosen['label']}' - {', '.join(dissent)} read different numbers; "
                       f"used the {ranked[0][1]} methods that agree.")
                if msg not in warnings:
                    warnings.append(msg)
            elif len(ranked) > 1:                                        # no majority: keep priority pick, force review
                clash_detail = [f"{m}={c['vals']}" for m, c in by_method.items()]
            gkey = (chosen["key"][0], pno, chosen["key"][1], chosen["key"][2])
            if field not in best or gkey < best[field]["gkey"]:
                best[field] = dict(gkey=gkey, label=chosen["label"], vals=chosen["vals"], years=years, page=pno + 1,
                                   method=chosen["method"], scale=scale, inferred=inferred,
                                   also_found_by=sorted(m for m, c in by_method.items()
                                                        if m != chosen["method"] and vec(c) == vec(chosen)),
                                   clash=clash_detail)

    fin, prov, flags = defaultdict(dict), {}, defaultdict(dict)
    for field, b in best.items():
        for y, v in zip(b["years"], b["vals"]):
            fin[field][y] = v * b["scale"]
            flags[field][y] = "check" if b["clash"] else "ok"
        prov[field] = dict(label=b["label"], page=b["page"], method=b["method"], scale=b["scale"],
                           years_inferred=b["inferred"], also_found_by=b["also_found_by"])
        if b["clash"]:
            disagreements.append(dict(field=field, page=b["page"], detail="; ".join(b["clash"])))
    page_low = " ".join(norm_label(texts[p]) for _, p, *_ in collected) if collected else ""
    page_has = {k for k in ("total current assets", "total current liabilities") if k in page_low}
    if re.search(r"due from banks|due to banks|customer deposits|deposits from customers|loans and advances to customers",
                 page_low):
        warnings.append("This looks like a bank: its statements have no current/non-current split or gross profit, "
                        "so the industrial-company ratios and Altman Z'' do not apply. Treat the output with care.")
    if re.search(r"insurance contract liabilities|insurance revenue|insurance service result|premiums? earned|"
                 r"net premiums|policyholder", page_low) and "insurance" not in " ".join(warnings).lower():
        warnings.append("This looks like an insurer: its statements have no current/non-current split or gross "
                        "profit, so current ratio, gross margin and Altman Z'' do not apply.")
    return dict(fin=dict(fin), prov=prov, flags=dict(flags), warnings=warnings, pages=pages,
                scale=doc_scale, currency=currency, disagreements=disagreements, page_has=sorted(page_has),
                page_rows=page_rows, bases=bases, scale_assumed=bool(doc_scale is None and collected))


def derive_fields(ex):
    """Fill gaps from accounting identities; mark them 'derived' so the UI can show them differently."""
    fin, flags = ex["fin"], ex["flags"]
    years = sorted({y for f in fin.values() for y in f})
    g = lambda f, y: fin.get(f, {}).get(y)

    def put(field, y, v):
        fin.setdefault(field, {})[y] = v
        flags.setdefault(field, {})[y] = "derived"
        ex["prov"].setdefault(field, dict(label="(derived)", page=None, method="identity", scale=None,
                                          years_inferred=False))

    # Liabilities printed in brackets (UK/IFRS style "Total liabilities (20,247)"): a liability total is never negative, so show the magnitude.
    # Left as read, working capital and the equity/liabilities ratio of the Altman Z'' come out wrong (1Spatial: Z'' +1.3 instead of -2.0).
    flipped = [f for f in ("total_current_liabilities", "total_liabilities") if fin.get(f) and all(v < 0 for v in fin[f].values())]
    for f in flipped:
        fin[f] = {y: -v for y, v in fin[f].items()}
    if flipped:
        ex["liabilities_negative"] = True
        good = [y for y in years if None not in (g("total_assets", y), g("total_liabilities", y), g("total_equity", y))
                and abs(g("total_assets", y) - (g("total_liabilities", y) + g("total_equity", y) + (g("redeemable_nci", y) or 0.0))) <= CFG["balance_tol"] * abs(g("total_assets", y))]
        ex["warnings"].append("Liabilities are printed in brackets (as negative numbers) in this report; shown here as positive amounts"
                              + (" - the balance sheet adds up after this correction." if good and len(good) == len([y for y in years if g("total_assets", y) is not None]) else "."))
    # an expense printed in brackets is still an expense
    if fin.get("interest_expense") and all(v < 0 for v in fin["interest_expense"].values()):
        fin["interest_expense"] = {y: -v for y, v in fin["interest_expense"].items()}

    # Some reports print costs as negatives (IFRS/Nordic style: "Cost of goods sold -6,252"). Detect that from the
    # gross-profit identity and show every cost line as a positive number, as the rest of the pipeline expects.
    neg_votes = pos_votes = 0
    for y in years:
        rev, cogs, gp = g("revenue", y), g("cogs", y), g("gross_profit", y)
        if None in (rev, cogs, gp) or not rev:
            continue
        tol = CFG["balance_tol"] * abs(rev)
        if cogs < 0 and abs(rev + cogs - gp) <= tol:
            neg_votes += 1
        elif cogs > 0 and abs(rev - cogs - gp) <= tol:
            pos_votes += 1
    cost_fields = ("cogs", "sales_marketing", "research_development", "general_admin", "sga")
    if neg_votes == pos_votes == 0:
        # no gross-profit identity to vote with: a cost line printed ONLY as negatives, in every year, while revenue is
        # positive, is sign convention (parentheses), not a credit
        vals = [v for f in cost_fields for v in fin.get(f, {}).values()]
        revs = [v for v in fin.get("revenue", {}).values()]
        if vals and all(v <= 0 for v in vals) and any(v < 0 for v in vals) and (not revs or all(r > 0 for r in revs)):
            neg_votes = 1
    if neg_votes > pos_votes:
        flipped = []
        for f in cost_fields:
            for y, v in list(fin.get(f, {}).items()):
                if v < 0:
                    fin[f][y] = -v
                    flipped.append(f)
        if flipped:
            ex["warnings"].append("Costs are printed as negative numbers in this report; shown here as positive "
                                  "expenses (cost of sales, operating-expense lines).")

    # "Income from operations" in a group with a finance arm (Mahindra) is revenue + investment income, i.e. the TOP LINE, not operating profit.
    # An "operating profit" at 95% or more of revenue next to a much smaller net income is that line: drop it and fall back to the approximation below.
    dropped = []
    for y in years:
        op, rev, ni = g("operating_income", y), g("revenue", y), g("net_income", y)
        if op is not None and rev and rev > 0 and op >= 0.95 * rev and (ni is None or ni < 0.6 * rev) and ex["flags"].get("operating_income", {}).get(y) != "derived":
            fin["operating_income"].pop(y, None)
            dropped.append(y)
    if dropped:
        if not fin.get("operating_income"):
            fin.pop("operating_income", None); ex["prov"].pop("operating_income", None); ex["flags"].pop("operating_income", None)
        ex["warnings"].append(f"'{'Income from operations'}' for FY{', FY'.join(str(y) for y in dropped)} is as large as revenue (it is revenue plus investment income, "
                              f"not operating profit); it was not used as EBIT.")

    # No operating-income line (Fox, many IFRS/US reports): approximate EBIT as pre-tax income + interest expense so the
    # Altman Z'' can still be computed. Marked approximate; never used for movements.
    approx = []
    for y in years:
        if g("operating_income", y) is None and g("pretax_income", y) is not None and g("interest_expense", y) is not None:
            put("operating_income", y, g("pretax_income", y) + abs(g("interest_expense", y)))
            ex["prov"]["operating_income"] = dict(label="(approximate EBIT)", page=None, method="approx-ebit",
                                                  scale=None, years_inferred=False)
            approx.append(y)
    if approx:
        ex["warnings"].append("No operating-income line in this report: EBIT for the Altman Z'' is approximated as "
                              "pre-tax income + interest expense, so the Z'' is approximate.")

    for y in years:
        mz = g("redeemable_nci", y) or 0.0           # mezzanine item between liabilities and equity
        if g("total_liabilities", y) is None and (g("total_liabilities_and_equity", y) or 0) > 0 \
                and g("total_equity", y) is not None:
            put("total_liabilities", y, g("total_liabilities_and_equity", y) - g("total_equity", y) - mz)
        if g("total_equity", y) is None and (g("total_assets", y) or 0) > 0 \
                and g("total_liabilities", y) is not None:
            put("total_equity", y, g("total_assets", y) - g("total_liabilities", y) - mz)
        if g("gross_profit", y) is None and g("revenue", y) is not None and g("cogs", y) is not None:
            put("gross_profit", y, g("revenue", y) - g("cogs", y))
        rev, cogs, gp = g("revenue", y), g("cogs", y), g("gross_profit", y)
        if None not in (rev, cogs, gp) and flags.get("gross_profit", {}).get(y) != "derived" \
                and abs(rev - cogs - gp) > CFG["balance_tol"] * abs(rev):
            # cost of sales is often split into several lines ("Cost of services", "Cost of products sold") and we
            # matched only one of them; revenue and gross profit are both reported, so their difference is the cost
            ex["warnings"].append(f"{y}: the cost-of-sales line did not reconcile with revenue and gross profit "
                                  f"(cost lines are probably split); cost of sales taken as revenue - gross profit.")
            put("cogs", y, rev - gp)
    share = _loan_share(ex)
    if share is not None and share >= 0.25:
        ex["warnings"].append(f"Loans are {share:.0%} of total assets: this is a lender or a group with a large finance arm. The Altman Z'' is built for industrial "
                              f"companies and its working-capital and equity terms do not describe a lender well - read it as a rough screen only.")
    return ex


def _loan_share(ex):
    """Loans as a share of total assets in the latest year (balance-sheet rows named 'Loans'), or None."""
    ta = ex["fin"].get("total_assets") or {}
    if not ta:
        return None
    y = max(ta)
    seen, total = set(), 0.0
    for pg in ex.get("page_rows") or []:
        if pg["kind"] != "balance" or y not in pg["years"]:
            continue
        idx = pg["years"].index(y)
        for r in pg["rows"]:
            n = norm_label(r["label"])
            if re.fullmatch(r"loans|loans receivable|loans and advances|loans and advances to customers|financial assets loans", n) and len(r["vals"]) > idx:
                key = (n, r["vals"][idx])
                if key not in seen:
                    seen.add(key)
                    total += r["vals"][idx] * (pg["scale"] or 1)
    return total / ta[y] if ta[y] else None


def validate(ex):
    """Accounting sanity checks per year. Returns list of dicts; also downgrades flags of involved fields."""
    fin, flags, tol = ex["fin"], ex["flags"], CFG["balance_tol"]
    years = sorted({y for f in fin.values() for y in f})
    g = lambda f, y: fin.get(f, {}).get(y)
    isderived = lambda f, y: flags.get(f, {}).get(y) == "derived"
    out = []

    def add(y, check, passed, detail, involved=()):
        out.append(dict(year=y, check=check, passed=bool(passed), detail=detail))
        if not passed:
            for f in involved:
                if y in flags.get(f, {}) and flags[f][y] == "ok":
                    flags[f][y] = "check"

    for y in years:
        ta, tle = g("total_assets", y), g("total_liabilities_and_equity", y)
        tl, te = g("total_liabilities", y), g("total_equity", y)
        tca = g("total_current_assets", y)
        rev, cogs, gp = g("revenue", y), g("cogs", y), g("gross_profit", y)
        ran_identity = False
        if ta is not None and tle is not None:
            ran_identity = True
            ok = abs(ta - tle) <= tol * abs(ta)
            add(y, "assets = liabilities + equity (reported totals)", ok,
                f"assets {ta:,.0f} vs liabilities+equity {tle:,.0f}", ["total_assets", "total_liabilities_and_equity"])
        if None not in (ta, tl, te) and not isderived("total_liabilities", y) and not isderived("total_equity", y):
            ran_identity = True
            mz = g("redeemable_nci", y) or 0.0
            ok = abs(ta - (tl + mz + te)) <= tol * abs(ta)
            if not ok and tle is not None and abs(ta - tle) <= tol * abs(ta) and 0 < tle - tl - te <= 0.9 * tle:
                # the reported totals agree with each other; what sits between liabilities and equity is an item we
                # did not name (redeemable preferred stock, non-controlling interest...). Say so, do not call it an error.
                ex["warnings"].append(f"{y}: total liabilities + total equity is {tle - tl - te:,.0f} short of total "
                                      f"assets - an item between liabilities and equity (e.g. redeemable preferred "
                                      f"stock or non-controlling interest); reported totals agree, confirm the item.")
                ok = True
            add(y, "assets = total liabilities + total equity" + (" (+ redeemable NCI)" if mz else ""), ok,
                f"assets {ta:,.0f} vs {tl + mz + te:,.0f}", ["total_assets", "total_liabilities", "total_equity"])
        if ta is not None and not ran_identity:
            add(y, "balance sheet identity could be verified", False,
                "reported totals missing: need 'total liabilities and equity', or both total liabilities and equity",
                ["total_assets"])
        if None not in (tca, ta):
            add(y, "current assets <= total assets", tca <= ta * (1 + tol),
                f"{tca:,.0f} vs {ta:,.0f}", ["total_current_assets", "total_assets"])
        if None not in (rev, cogs, gp) and not isderived("gross_profit", y):
            add(y, "revenue - cost of sales = gross profit", abs(rev - cogs - gp) <= tol * abs(rev),
                f"{rev - cogs:,.0f} vs {gp:,.0f}", ["revenue", "cogs", "gross_profit"])
        if rev is not None:
            add(y, "revenue is positive", rev > 0, f"{rev:,.0f}", ["revenue"])
        # only require a statement's fields for years where that statement has a column at all
        stmts_present = {FIELDS[f][0] for f in fin if f in FIELDS and y in fin[f]}
        optional = {f for f, ph in (("total_current_assets", "total current assets"),
                                    ("total_current_liabilities", "total current liabilities"))
                    if ph not in ex.get("page_has", [ph])}      # unclassified balance sheet: nothing to extract
        missing = [f for f in REQUIRED if FIELDS[f][0] in stmts_present and g(f, y) is None and f not in optional]
        if "revenue" in missing and g("gross_profit", y) is None and g("cogs", y) is None \
                and any(g(f, y) is not None for f in ("net_income", "operating_income")):
            # no revenue row and no gross profit / cost of sales either: a pre-revenue or holding company, not a miss
            missing.remove("revenue")
            note = f"{y}: no revenue line on the income statement (pre-revenue or holding company?) - confirm."
            if note not in ex["warnings"]:
                ex["warnings"].append(note)
        add(y, "required fields present", not missing, "missing: " + ", ".join(missing) if missing else "all present")
    # a statement page was found but yielded nothing: the numbers on the dashboard would silently lack a whole statement
    for kind, label in (("income", "income statement"), ("balance", "balance sheet")):
        if ex.get("pages", {}).get(kind) and fin and not any(FIELDS[f][0] == kind for f in fin if f in FIELDS):
            out.append(dict(year="all", check=f"{label} line items extracted", passed=False,
                            detail=f"page {[p + 1 for p in ex['pages'][kind]]} was chosen as the {label} but no line "
                                   f"item was read from it - wrong page or unreadable layout; use force_pages"))
    # year-over-year plausibility. A total that jumps >25x because one year is a bare percentage / note number
    # (the smaller figure, in the report's own units, is <= 100) is a misread column: fail the check. A step change
    # that large with ordinary-sized figures is usually a real event (disposal, wind-down): note it, do not fail.
    for f in ("total_assets", "total_liabilities_and_equity", "revenue", "total_equity"):
        unit = (ex.get("prov", {}).get(f, {}).get("scale")) or 1
        ys = [y for y in years if g(f, y) not in (None, 0)]
        for a, b in zip(ys, ys[1:]):
            lo, hi = sorted((abs(g(f, a)), abs(g(f, b))))
            if lo and hi / lo > 25:
                detail = f"{g(f, a):,.0f} ({a}) vs {g(f, b):,.0f} ({b}): a {hi / lo:,.0f}x change"
                if lo / unit <= 100:
                    add(b, f"year-over-year change in {FIELD_LABELS.get(f, f)} is plausible", False,
                        detail + " - the smaller figure looks like a percentage or note number, i.e. a misread column", [f])
                else:
                    note = f"{FIELD_LABELS.get(f, f)}: {detail} - a step change this large is usually a real event " \
                           f"(disposal, wind-down); confirm it is not a misread column."
                    if note not in ex["warnings"]:
                        ex["warnings"].append(note)
    if not fin:
        out.append(dict(year="all", check="any figures extracted", passed=False,
                        detail="no line items were extracted - wrong pages or an unreadable layout; use force_pages"))
    ex["validation"] = out
    bs = ex.get("bases") or {}
    if bs.get("balance") and bs.get("income"):
        out.append(dict(year="all", check="balance sheet and income statement are from the same set of accounts", passed=bs["balance"] == bs["income"],
                        detail=f"balance sheet: {bs['balance']}; income statement: {bs['income']}"))
    # no unit stated: for an Indian report the figures are almost never whole rupees, and a tiny revenue in a large-company report is the same signal
    revs = [v for v in (ex["fin"].get("revenue") or {}).values() if v]
    if ex.get("scale_assumed") and (ex.get("currency") == "INR" or (revs and max(abs(v) for v in revs) < 1e6)):
        out.append(dict(year="all", check="unit statement found on the statement pages", passed=False,
                        detail=f"none found; figures taken as whole {ex.get('currency') or 'currency'} units - confirm against the PDF (crore / lakh / thousands?)"))
    for d in ex.get("disagreements", []):
        out.append(dict(year="all", check=f"extraction methods agree: {FIELD_LABELS.get(d['field'], d['field'])}",
                        passed=False, detail=d["detail"]))
    ex["needs_review"] = any(not v["passed"] for v in out)
    # HARD failures: inputs that cannot be right. Everything built on them (the Z'' zone, the explanations, the tier) is withheld rather than shown.
    hard_checks = ("assets = ", "revenue is positive", "year-over-year change in", "balance sheet and income statement are from the same set")
    ex["hard_failures"] = [v for v in out if not v["passed"] and v["check"].startswith(hard_checks)]
    ex["bad_years"] = sorted({v["year"] for v in ex["hard_failures"] if v["year"] != "all"})
    ex["all_years_bad"] = any(v["year"] == "all" for v in ex["hard_failures"])
    return ex


# ---------------------------------------------------------------------------------------------------------------------
# v7.5: gap filling. When a line the Altman Z'' (or the required ratios) needs was not read, try in this order, never guessing:
#   1. accounting identities (total assets = liabilities + equity, current assets = assets - non-current assets, EBIT = gross profit - operating expenses ...)
#   2. a candidate row on the statement page itself (the extractor read it but could not name it), accepted only if it is unambiguous and passes the identity checks
#   3. the model reads the statement page for just that line; accepted only if the label and the numbers are verbatim on the page and the identity checks pass
#   4. otherwise it stays missing, with the candidates listed, and the auditor enters it (set_value / fill_missing)
# Every value that was not read directly is flagged ('derived' / 'check') and listed in result['gaps'].
# ---------------------------------------------------------------------------------------------------------------------
GAP_FIELDS = ("total_current_assets", "total_current_liabilities", "total_assets", "total_liabilities", "total_equity", "retained_earnings", "operating_income", "revenue", "net_income")
Z_INPUTS = ("total_current_assets", "total_current_liabilities", "total_assets", "retained_earnings", "operating_income", "total_equity", "total_liabilities")
_GAP_KIND = dict(total_current_assets="balance", total_current_liabilities="balance", total_assets="balance", total_liabilities="balance", total_equity="balance", retained_earnings="balance",
                 operating_income="income", revenue="income", net_income="income", total_noncurrent_assets="balance", total_noncurrent_liabilities="balance", total_operating_expenses="income")
_GAP_HINT = dict(
    total_current_assets=re.compile(r"\bcurrent assets\b"), total_current_liabilities=re.compile(r"\bcurrent liabilities\b"),
    total_assets=re.compile(r"\btotal assets\b"), total_liabilities=re.compile(r"\btotal liabilities\b"),
    total_equity=re.compile(r"\btotal (share|stock)?holders? equity\b|\btotal equity\b|\btotal (share|stock)?holders? funds\b"),
    retained_earnings=re.compile(r"retained|accumulated (earnings|profits?|deficit|losses|gains)|undistributed earnings|earnings reinvested|profit and loss (account|reserve)"),
    operating_income=re.compile(r"\boperating (profit|income|result|earnings|loss)\b|\b(profit|income|loss) from operat"),
    revenue=re.compile(r"\b(net )?(sales|revenues?|turnover)\b"), net_income=re.compile(r"\bnet (income|profit|earnings|loss|result)\b|\b(profit|loss) for the (financial )?(year|period)\b|\bprofit after tax"),
    total_noncurrent_assets=re.compile(r"\bnon ?current assets\b|\blong term assets\b"), total_noncurrent_liabilities=re.compile(r"\bnon ?current liabilities\b|\blong term liabilities\b"),
    total_operating_expenses=re.compile(r"\btotal operating (expenses|costs)\b|^operating expenses$"))
_GAP_DEF = dict(
    total_current_assets="Total current assets (the subtotal of the current assets)", total_current_liabilities="Total current liabilities (the subtotal of the current liabilities)",
    total_assets="Total assets", total_liabilities="Total liabilities (all liabilities, excluding equity)", total_equity="Total equity (including non-controlling interests)",
    retained_earnings="Retained earnings / accumulated deficit. If both 'Other retained earnings' and 'Total retained earnings' are printed, use the total",
    operating_income="Operating profit / income from operations (before interest and taxes)", revenue="Revenue / net sales (the top line)", net_income="Net income / profit for the year (consolidated)")
_CURRENT_ONLY = {"total_current_assets", "total_current_liabilities"}
# rows that merely mention a line (a roll-forward, an appropriation, a ratio) and are never the line itself
_GAP_REJECT = re.compile(r"\b(brought forward|carried forward|opening|closing|movements?|changes? in|increase|decrease|appropriations?|transfers?|dividends?|per share|ratio|days|turnover ratio|reclassif\w*)\b")


def _gap_sane(field, y, v, fin, tol=0.01):
    """Plausibility and identity checks for one candidate value (absolute units) against what is already known for the year."""
    g = lambda f: (fin.get(f) or {}).get(y)
    ta, tl, te, rev = g("total_assets"), g("total_liabilities"), g("total_equity"), g("revenue")
    mz = g("redeemable_nci") or 0.0
    if field == "total_current_assets": return v > 0 and (ta is None or v <= ta * (1 + tol))
    if field == "total_current_liabilities": return v > 0 and (tl is None and ta is None or v <= (tl if tl is not None else ta) * (1 + tol))
    if field == "total_assets":
        if v <= 0: return False
        tle = g("total_liabilities_and_equity")
        if tle is not None and abs(v - tle) > tol * v: return False
        return tl is None or te is None or abs(v - (tl + te + mz)) <= tol * v or tle is not None
    if field == "total_liabilities":
        if v <= 0 or (ta is not None and v > ta * (1 + tol)): return False
        return ta is None or te is None or abs(ta - (v + te + mz)) <= tol * ta or g("total_liabilities_and_equity") is not None
    if field == "total_equity": return ta is None or tl is None or abs(ta - (tl + v + mz)) <= tol * ta or g("total_liabilities_and_equity") is not None
    if field == "retained_earnings": return ta is None or abs(v) <= 3 * ta
    if field in ("operating_income", "net_income"): return rev is None or rev <= 0 or abs(v) <= 1.5 * rev
    if field == "revenue": return v > 0
    return True


def _gap_candidates(ex, field):
    """Rows on the statement pages of the right kind whose label looks like the field, best first. Each: dict(label, norm, rank, methods, by_year={year: absolute value}, page)."""
    hint = _GAP_HINT.get(field); out = {}
    if hint is None: return [], (lambda c: (0, 0))
    for pg in ex.get("page_rows") or []:
        if pg["kind"] != _GAP_KIND[field]: continue
        for r in pg["rows"]:
            n = norm_label(r["label"])
            if not n or not hint.search(n) or _GAP_REJECT.search(n): continue
            if field in _CURRENT_ONLY and re.search(r"\bnon ?current\b|\blong term\b", n): continue
            if field in ("total_assets", "total_liabilities") and re.search(r"\bcurrent\b|\bnon ?current\b|\band equity\b|\band stockholders|\band shareholders", n): continue
            if field == "total_noncurrent_assets" and re.search(r"\bcurrent assets\b", n) and not re.search(r"\bnon ?current\b", n): continue
            if field in ("operating_income", "net_income", "revenue") and any(x in n for x in ("per share", "percent", "margin", "before", "adjusted", "comprehensive", "discontinued", "noncontrolling", "non controlling", "minority", "excluding")): continue
            if field == "revenue" and re.search(r"\b(cost|of sales|expenses?|growth|tax)\b", n): continue
            key = n; c = out.setdefault(key, dict(label=r["label"], norm=n, methods=set(), by_year={}, page=pg["page"], text=pg.get("text", "")))
            c["methods"].add(r["method"]); vals = r["vals"]
            if len(vals) >= len(pg["years"]) and not c["by_year"]:
                c["by_year"] = {y: v * pg["scale"] for y, v in zip(pg["years"], vals[-len(pg["years"]):])}
                if ex.get("liabilities_negative") and field in ("total_liabilities", "total_current_liabilities", "total_noncurrent_liabilities"):
                    c["by_year"] = {y: (-v if v < 0 else v) for y, v in c["by_year"].items()}      # liabilities printed in brackets
    def rank(c):
        n = c["norm"]; r = 0
        if n.startswith("total "): r -= 3
        if re.search(r"^(other|attributable|of which|amounts)\b|attributable", n): r += 2
        return (r, -len(c["methods"]))
    return sorted((c for c in out.values() if c["by_year"]), key=rank), rank


def _other_equity_row(ex):
    """The balance-sheet row 'Other equity' / 'Reserves and surplus' with its values by year (absolute units), or None."""
    for pg in ex.get("page_rows") or []:
        if pg["kind"] != "balance" or not pg["years"]:
            continue
        for r in pg["rows"]:
            if re.fullmatch(r"(other equity|reserves and surplus|reserves)( \d+[a-z]?)?", norm_label(r["label"])) and len(r["vals"]) >= len(pg["years"]):
                vals = r["vals"][-len(pg["years"]):]
                return dict(label=r["label"], page=pg["page"], by_year={y: v * (pg["scale"] or 1) for y, v in zip(pg["years"], vals)})
    return None


def _unambiguous(cands, rank):
    """One clear winner: a plain 'total ...' style row, never an 'other ...' / 'attributable ...' sub-line, and strictly better than the runner-up."""
    return bool(cands) and rank(cands[0])[0] <= 0 and (len(cands) == 1 or rank(cands[0])[0] < rank(cands[1])[0])


GAP_SYSTEM = ("You read one financial statement page and copy specific line items from it. Never calculate, estimate or use outside knowledge. For each requested line return the row label EXACTLY as printed "
              "and each year's number EXACTLY as printed (same digits, commas and brackets, without note numbers or percentages). If the line is not on the pages, leave it out. "
              "Return JSON: {\"items\": [ {\"field\": <key>, \"label\": <label as printed>, \"values\": {\"<year>\": \"<number as printed>\"}} ]}.")


def _llm_read_rows(ex, missing, llm_fn):
    """missing: {field: [years]}. Returns {field: (label, {year: absolute value}, page)} for answers whose label and numbers occur verbatim, in order, on a statement page."""
    pages = {}
    for kind in ("balance", "income"):
        pgs = [p for p in ex.get("page_rows") or [] if p["kind"] == kind]
        pages[kind] = pgs
    want = {f: ys for f, ys in missing.items() if f in _GAP_DEF}
    if not want or not any(pages.values()): return {}
    body = []
    for kind in ("balance", "income"):
        for p in pages[kind]: body.append(f"=== {kind} statement, PDF page {p['page']} (figures in {('units of ' + format(p['scale'], 'g')) if p['scale'] else 'units'}; year columns: {', '.join(str(y) for y in p['years'])}) ===\n{p['text'][:9000]}")
    ask = "\n".join(f"- {f}: {_GAP_DEF[f]} (years {', '.join(str(y) for y in ys)})" for f, ys in want.items())
    try: data = _parse_json(llm_fn(GAP_SYSTEM, "\n\n".join(body) + "\n\nLines to find:\n" + ask + "\n\nReturn the JSON object now."))
    except Exception: return {}
    out = {}
    for it in (data or {}).get("items") or []:
        f = str(it.get("field") or "")
        if f not in want or f in out or not isinstance(it.get("values"), dict) or not it.get("label"): continue
        label = str(it["label"]); vals = {}; page = None; verified = False
        for p in pages[_GAP_KIND[f]]:
            flat = re.sub(r"\s+", " ", p["text"]); low = flat.lower().replace("’", "'"); lab = re.sub(r"\s+", " ", label.lower()).strip()
            pos = low.find(lab[:40]) if lab else -1
            if pos < 0: continue
            window = flat[pos: pos + len(label) + 220]; idx = 0; ok = True; got = {}
            for y in sorted((y for y in p["years"] if str(y) in it["values"]), key=lambda y: p["years"].index(y)):
                s = str(it["values"][str(y)]).strip(); k = window.find(s, idx)
                num = parse_number(s.replace("(", "(").strip()) if s else None
                if k < 0 or num is None: ok = False; break
                idx = k + len(s); got[y] = num * p["scale"]
            if ok and got and len(got) == len([y for y in p["years"]]): vals, page, verified = got, p["page"], True; break
        if verified: out[f] = (label, vals, page)
    return out


def _label_ok(field, label, vals, fin):
    """A line read by the model is accepted only if its label is this field's label, or at least not another statement line. Fields with no common synonym (retained
    earnings) need their own words; a line whose numbers are exactly another extracted field's numbers (retained earnings 'read' from the total-equity line) is never accepted."""
    lab = re.sub(r"\s+", " ", str(label or "").lower())
    hint = _GAP_HINT.get(field)
    if hint is not None and hint.search(lab): return True
    for g, d in fin.items():
        if g != field and vals and all(isinstance(d.get(y), (int, float)) and abs(d[y] - v) <= 0.5 for y, v in vals.items()): return False
    return field != "retained_earnings"


def fill_gaps(ex, llm_fn=None):
    """Fill what the extractor missed, in the safe order described above. Mutates and returns ex; ex['gap_report'] lists every action and every unresolved input."""
    fin, flags, prov = ex["fin"], ex["flags"], ex["prov"]; report = []; ex["gap_report"] = report
    years = sorted({y for f in fin.values() for y in f})
    if not years: return ex
    unclassified = "total current assets" not in (ex.get("page_has") or ["total current assets"])
    nofit = any("looks like a bank" in w or "looks like an insurer" in w for w in ex.get("warnings", []))
    pretty = lambda f: FIELD_LABELS.get(f, f)
    def put(field, y, v, how, label, page=None, flag="check"):
        fin.setdefault(field, {})[y] = v; flags.setdefault(field, {})[y] = flag
        if field not in prov:                      # a field the extractor already read in another year keeps its own provenance
            prov[field] = dict(label=label, page=page, method=how, scale=None, years_inferred=False)
    def years_of(kind):                                  # years for which that statement has any figure at all
        return sorted({y for f, d in fin.items() if f in FIELDS and FIELDS[f][0] == kind for y in d})
    def missing_map(fields):
        out = {}
        for f in fields:
            ys = [y for y in years_of(_GAP_KIND.get(f, "balance")) if y not in fin.get(f, {})]
            if ys: out[f] = ys
        return out
    def applicable(f):
        """A bank/insurer or an unclassified balance sheet has no current/non-current split: those inputs are not defined, so do not go looking for them."""
        return not (f in _CURRENT_ONLY and (unclassified or nofit))
    helper = {}
    def helper_vals(h):
        if h in helper: return helper[h]
        res = {}; cands, rank = _gap_candidates(ex, h)
        if _unambiguous(cands, rank): res = cands[0]["by_year"]
        helper[h] = res; return res
    # 1. identities
    for y in years:
        g = lambda f: fin.get(f, {}).get(y); mz = g("redeemable_nci") or 0.0
        def derive(field, v, how, detail):
            if field in fin and y in fin[field]: return
            if not _gap_sane(field, y, v, fin): return
            put(field, y, v, "identity", "(derived)", None, "derived"); report.append(dict(field=field, year=y, how="derived", detail=detail))
        if g("total_assets") is None:
            if g("total_liabilities_and_equity") is not None: derive("total_assets", g("total_liabilities_and_equity"), "identity", "total liabilities and equity")
            elif g("total_liabilities") is not None and g("total_equity") is not None: derive("total_assets", g("total_liabilities") + g("total_equity") + mz, "identity", "total liabilities + total equity")
        if g("total_liabilities") is None and g("total_assets") is not None and g("total_equity") is not None:
            derive("total_liabilities", g("total_assets") - g("total_equity") - mz, "identity", "total assets - total equity")
        if g("total_current_assets") is None and applicable("total_current_assets") and g("total_assets") is not None and y in helper_vals("total_noncurrent_assets"):
            derive("total_current_assets", g("total_assets") - helper_vals("total_noncurrent_assets")[y], "identity", "total assets - non-current assets")
        if g("total_current_liabilities") is None and applicable("total_current_liabilities") and g("total_liabilities") is not None and y in helper_vals("total_noncurrent_liabilities"):
            derive("total_current_liabilities", g("total_liabilities") - helper_vals("total_noncurrent_liabilities")[y], "identity", "total liabilities - non-current liabilities")
        if g("operating_income") is None and g("gross_profit") is not None and y in helper_vals("total_operating_expenses"):
            derive("operating_income", g("gross_profit") - helper_vals("total_operating_expenses")[y], "identity", "gross profit - total operating expenses")
    # 2. a candidate row on the statement page
    for f in [f for f in GAP_FIELDS if f in missing_map(GAP_FIELDS) and applicable(f)]:
        miss = missing_map([f])[f]; cands, rank = _gap_candidates(ex, f)
        if not _unambiguous(cands, rank): continue
        c = cands[0]; ys = [y for y in miss if y in c["by_year"]]
        if ys and all(_gap_sane(f, y, c["by_year"][y], fin) for y in ys):
            for y in ys: put(f, y, c["by_year"][y], "gap-candidate", c["label"], c["page"], "check")
            report.append(dict(field=f, year=",".join(map(str, ys)), how="candidate row", detail=f"'{c['label']}' on PDF page {c['page']}"))
    # 2b. An Indian balance sheet has no retained-earnings line: "Other equity" (reserves and surplus, retained earnings included) is the closest one.
    # It is a stand-in, flagged everywhere, because the real retained earnings sit in the equity note.
    miss_re = missing_map(["retained_earnings"]).get("retained_earnings")
    if miss_re:
        prox = _other_equity_row(ex)
        ys = [y for y in miss_re if prox and y in prox["by_year"]]
        if ys:
            for y in ys:
                put("retained_earnings", y, prox["by_year"][y], "proxy-other-equity", prox["label"], prox["page"], "check")
            prov["retained_earnings"]["method"] = "proxy-other-equity"
            report.append(dict(field="retained_earnings", year=",".join(map(str, ys)), how="stand-in",
                               detail=f"the balance sheet has no retained-earnings line; '{prox['label']}' (PDF p.{prox['page']}) is used instead, so the Altman Z'' is approximate - the true figure is in the equity note"))
    # 3. the model reads the page, every answer verified verbatim
    still = {f: ys for f, ys in missing_map(GAP_FIELDS).items() if applicable(f)}
    if llm_fn is not None and still:
        for f, (label, vals, page) in _llm_read_rows(ex, still, llm_fn).items():
            ys = [y for y in still[f] if y in vals]
            if ys and _label_ok(f, label, {y: vals[y] for y in ys}, fin) and all(_gap_sane(f, y, vals[y], fin) for y in ys):
                for y in ys: put(f, y, vals[y], "gap-llm", label, page, "check")
                report.append(dict(field=f, year=",".join(map(str, ys)), how="read by the model", detail=f"'{label}' on PDF page {page}; label and numbers found verbatim on the page - confirm against the PDF"))
    # 4. what is still missing: candidates for the auditor
    for f, ys in missing_map(GAP_FIELDS).items():
        if f in _CURRENT_ONLY and (unclassified or nofit):
            report.append(dict(field=f, year=",".join(map(str, ys)), how="not applicable", detail="the balance sheet has no current/non-current split, so the Altman Z'' and current ratio are not defined for this report")); continue
        cl, _ = _gap_candidates(ex, f); cands = [dict(label=c["label"], page=c["page"], values={str(y): v for y, v in c["by_year"].items()}) for c in cl][:5]
        report.append(dict(field=f, year=",".join(map(str, ys)), how="missing", detail="not found; enter it with forte.fill_missing(result)", candidates=cands))
    for r in report:
        if r["how"] in ("derived", "candidate row", "read by the model", "stand-in"):
            msg = f"{pretty(r['field'])} FY{r['year']} was not read directly: {r['how']} - {r['detail']}."
            if msg not in ex["warnings"]: ex["warnings"].append(msg)
    return ex


# ---------- the auditor's part: enter what could not be found ----------
def missing_inputs(result, fields=Z_INPUTS):
    fin = result["financials"]; years = sorted({y for d in fin.values() for y in d}, reverse=True)[:2]
    unclassified = any(r.get("how") == "not applicable" for r in result.get("gaps") or [])
    return [(f, y) for f in fields if not (unclassified and f in _CURRENT_ONLY) for y in years if (fin.get(f) or {}).get(y) is None]


def set_value(result, field, year, value, units="report", force=False, show=True):
    """Enter a value the tool could not read. value is in the report's own units (as printed in the PDF) unless units='absolute'. Checked against the other figures of that year;
    recomputes the ratios, the Altman Z'' and the dashboard, and marks the value 'entered by auditor'."""
    fin = result["financials"]; y = str(year); scale = 1 if units == "absolute" else (result.get("meta", {}).get("scale") or 1); v = float(value) * scale
    fin_i = {f: {str(k): x for k, x in d.items()} for f, d in fin.items()}
    if not force and not _gap_sane(field, y, v, fin_i):
        msg = f"{pretty_field(field)} {y} = {v:,.0f} does not fit the other figures of that year (balance sheet identity / size). Check the number and units, or pass force=True."
        if show: print(msg)
        return dict(ok=False, message=msg)
    fin.setdefault(field, {})[y] = v
    result.setdefault("field_status", {}).setdefault(field, {})[y] = "manual"
    result.setdefault("provenance", {})[field] = dict(label="(entered by auditor)", page=None, method="manual", scale=None, years_inferred=False)
    left = []                                   # drop this year from the 'missing' entry for the field; keep the entry if other years are still missing
    for g in result.get("gaps") or []:
        if g["field"] == field and g["how"] == "missing":
            yrs = [x for x in str(g["year"]).split(",") if x and x != y]
            if not yrs: continue
            g = dict(g, year=",".join(yrs))
        left.append(g)
    result["gaps"] = left
    fin_int = {f: {int(k): x for k, x in d.items()} for f, d in fin.items()}; rat = compute_ratios(fin_int)
    result["ratios"] = {str(k): {n: (round(x, 4) if isinstance(x, float) else x) for n, x in r.items()} for k, r in rat.items()}
    try: result["figure"] = build_dashboard(fin_int, rat, result.get("interpretations", []), result.get("meta", {}))
    except Exception: pass
    if show:
        z = (result["ratios"].get(y) or {}).get("altman_z2")
        print(f"{pretty_field(field)} FY{y} set to {v:,.0f} (entered by auditor)." + (f" Altman Z'' FY{y} is now {z:.3f} ({z_zone(z)})." if z is not None else ""))
    return dict(ok=True, message="ok")


def revalidate(result):
    """Re-run accounting checks, ratios and hard-check gating after a manual value edit."""
    fin_raw = result.get("financials") or {}
    fin_int = {f: {int(k): v for k, v in d.items()} for f, d in fin_raw.items()}
    fs_raw = result.get("field_status") or {}
    flags = {f: {int(k): s for k, s in d.items()} for f, d in fs_raw.items()}
    meta = result.get("meta") or {}
    basis = meta.get("basis")
    bases = {"balance": basis, "income": basis} if basis in ("consolidated", "standalone") else {}
    sp = meta.get("statement_pages") or {}
    pages = {k: [int(p) - 1 for p in v] for k, v in sp.items()} if isinstance(sp, dict) else {}
    ex = dict(
        fin=fin_int,
        flags=flags,
        prov=result.get("provenance") or {},
        warnings=list(result.get("warnings") or []),
        pages=pages,
        bases=bases,
        scale=meta.get("scale"),
        currency=meta.get("currency"),
        scale_assumed=False,
        disagreements=[],
        page_has=["total current assets", "total current liabilities"],
    )
    validate(ex)
    rat = compute_ratios(fin_int)
    gate = _gate(ex, rat)
    result["validation"] = ex["validation"]
    result["warnings"] = ex["warnings"]
    result["field_status"] = {f: {str(y): s for y, s in d.items()} for f, d in ex["flags"].items()}
    result["ratios"] = {str(k): {n: (round(x, 4) if isinstance(x, float) else x) for n, x in r.items()} for k, r in rat.items()}
    meta["gated"] = gate["gated"]
    meta["blocked_years"] = gate["blocked_years"]
    meta["needs_review"] = ex["needs_review"]
    meta["checks"] = dict(passed=sum(v["passed"] for v in ex["validation"]), failed=sum(not v["passed"] for v in ex["validation"]))
    result["meta"] = meta
    try:
        result["figure"] = build_dashboard(fin_int, rat, result.get("interpretations", []), meta)
    except Exception:
        pass
    return result


def pretty_field(f): return FIELD_LABELS.get(f, f)


def show_gaps(result, show=True):
    """What the tool did NOT read straight from a statement row: derived from identities, taken from a candidate row, read by the model (verified verbatim), entered by the auditor, or still missing."""
    gaps = result.get("gaps") or []; fs = result.get("field_status") or {}
    manual = [(f, y) for f, d in fs.items() for y, st in d.items() if st == "manual"]
    if show:
        if not gaps and not manual: print("Every figure was read straight from a statement row; nothing was derived, guessed or entered by hand.")
        order = ("derived", "stand-in", "candidate row", "read by the model", "missing", "not applicable")
        for g in sorted(gaps, key=lambda g: order.index(g["how"]) if g["how"] in order else 9):
            print(f"  {g['how'].upper():18s} {pretty_field(g['field'])} FY{g['year']}: {g['detail']}")
        for f, y in manual: print(f"  {'ENTERED BY HAND':18s} {pretty_field(f)} FY{y}")
        if any(g["how"] == "missing" for g in gaps): print("  -> forte.fill_missing(result) asks for the Altman Z'' inputs that are still missing.")
    return gaps


def fill_missing(result, ask=input, fields=Z_INPUTS):
    """Asks, one by one, for the Altman Z'' inputs that are still missing. Type the number as printed in the report (e.g. 4,064,922), or press Enter to skip."""
    todo = missing_inputs(result, fields)
    if not todo: print("Nothing is missing for the Altman Z''."); return result
    cand = {g["field"]: g.get("candidates") or [] for g in result.get("gaps") or []}
    scale = result.get("meta", {}).get("scale") or 1; unit = {1e3: "thousands", 1e5: "lakhs", 1e6: "millions", 1e7: "crores", 1e9: "billions"}.get(scale, "whole units")
    for f, y in todo:
        print(f"\n{pretty_field(f)} FY{y} was not found." + (" Rows that looked related on the statement page:" if cand.get(f) else ""))
        for c in cand.get(f, []): print(f"   '{c['label']}' (PDF p.{c['page']}): " + ", ".join(f"{k}: {v / scale:,.0f}" for k, v in c["values"].items()))
        while True:
            raw = (ask(f"Enter {pretty_field(f)} FY{y} in {unit} as printed in the report (Enter to skip): ") or "").strip()
            if not raw: break
            neg = raw.startswith("(") and raw.endswith(")") or raw.startswith("-")
            try: num = float(re.sub(r"[^\d.]", "", raw)) * (-1 if neg else 1)
            except ValueError: print("   not a number, try again"); continue
            if set_value(result, f, y, num)["ok"]: break
    return result



# ---------- deterministic ratios + Altman Z'' ----------
def altman_z2(tca, tcl, ta, re_, ebit, te, tl):
    """Altman Z'' (1995 revision for non-manufacturers; uses BOOK equity, so no market cap needed).
    Z'' = 6.56*WC/TA + 3.26*RE/TA + 6.72*EBIT/TA + 1.05*BookEquity/TL.  Zones: >2.6 safe, 1.1-2.6 grey, <1.1 distress."""
    if None in (tca, tcl, ta, re_, ebit, te, tl) or ta == 0 or tl == 0:
        return None
    return 6.56 * (tca - tcl) / ta + 3.26 * re_ / ta + 6.72 * ebit / ta + 1.05 * te / tl


def z_zone(z):
    return None if z is None else ("Safe" if z > 2.6 else "Grey" if z >= 1.1 else "Distress")


def compute_ratios(fin):
    years = sorted({y for f in fin.values() for y in f})
    g = lambda f, y: fin.get(f, {}).get(y)
    div = lambda a, b: a / b if a is not None and b not in (None, 0) else None
    out = {}
    for y in years:
        tca, tcl, ta = g("total_current_assets", y), g("total_current_liabilities", y), g("total_assets", y)
        tl, te, ni, rev, gp = g("total_liabilities", y), g("total_equity", y), g("net_income", y), g("revenue", y), g("gross_profit", y)
        z = altman_z2(tca, tcl, ta, g("retained_earnings", y), g("operating_income", y), te, tl)
        out[y] = dict(
            current_ratio=div(tca, tcl),
            working_capital=(tca - tcl) if None not in (tca, tcl) else None,
            liabilities_to_equity=div(tl, te),      # total liabilities / total equity (not interest-bearing debt only)
            gross_margin=div(gp, rev),
            net_margin=div(ni, rev),
            roa=div(ni, ta),
            altman_z2=z,
            altman_zone=z_zone(z),
        )
    return out


_Z_PARTS = (("Current assets", "total_current_assets"), ("Current liabilities", "total_current_liabilities"), ("Total assets", "total_assets"), ("Retained earnings", "retained_earnings"),
            ("Operating income (EBIT)", "operating_income"), ("Total equity", "total_equity"), ("Total liabilities", "total_liabilities"))

def show_altman(result, show=True):
    """Altman Z'' built step by step from the extracted table (latest two years). Says exactly which line is missing if it cannot be computed."""
    fin = result["financials"]; est = (result.get("provenance") or {}).get("operating_income", {}).get("method") == "approx-ebit"
    prox = (result.get("provenance") or {}).get("retained_earnings", {}).get("method") == "proxy-other-equity"
    years = sorted({y for d in fin.values() for y in d}, reverse=True)[:2]; out = {}
    _blocked = {int(b) for b in ((result.get("meta") or {}).get("blocked_years") or [])}
    for y in years:
        if y in _blocked or (str(y) in {str(b) for b in _blocked}):
            out[y] = None
            if show: print(f"FY{y}: Z'' withheld - the extracted numbers for this year failed a hard check ({(result.get('meta') or {}).get('gated') or 'see validation'}).")
            continue
        vals = [(lab, (fin.get(f) or {}).get(y)) for lab, f in _Z_PARTS]; missing = [lab for lab, v in vals if v is None]
        if missing:
            out[y] = None
            if show: print(f"FY{y}: Z'' cannot be computed - not found in the extracted statements: {', '.join(missing)}. Enter them with  forte.fill_missing(result)")
            continue
        tca, tcl, ta, re_, ebit, te, tl = [v for _, v in vals]
        terms = [("X1 (current assets - current liabilities) / total assets", (tca - tcl) / ta, 6.56), ("X2 retained earnings / total assets", re_ / ta, 3.26),
                 ("X3 EBIT / total assets", ebit / ta, 6.72), ("X4 total equity / total liabilities", te / tl, 1.05)]
        z = sum(w * x for _, x, w in terms); zone = z_zone(z); out[y] = dict(z=z, zone=zone, terms=[(n, x, w, w * x) for n, x, w in terms])
        if show:
            print(f"FY{y}")
            for n, x, w, c in out[y]["terms"]: print(f"   {n:58s} {x:8.4f} x {w:<5} = {c:+.3f}")
            print(f"   Z'' = {z:.3f} -> {zone}  (Safe > 2.6, Grey 1.1-2.6, Distress < 1.1)")
    if show and est: print("note: no usable operating-income line in this report, so EBIT = pre-tax income + interest expense (approximate).")
    if show and prox: print("note: no retained-earnings line on the balance sheet, so 'Other equity' stands in for it (approximate).")
    return out


HEADING_RE = re.compile(
    r"^(item\s+\d+[a-c]?[\.\:]|note\s+\d+|management.s discussion|results of operations|"
    r"liquidity and capital resources|risk factors|critical accounting|directors.? report|strategic report|"
    r"financial review|business review|operating and financial review|"
    r"notes to (the )?(consolidated )?financial statements)", re.I)
SECTION_TYPES = [
    ("mdna", r"management.s discussion|results of operations|liquidity and capital|financial review|"
             r"operating review|md&a|overview of (financial )?performance|directors.? report|report of the directors|"
             r"strategic report|business review|operating and financial review|"
             r"financial commentary|management (report|commentary)|review of operations|"
             r"cfo.s? (review|report)|year in review|performance review"),
    ("risk", r"risk factors|principal risks"),
    ("notes", r"^notes? \d+|notes to (the )?(consolidated )?financial statements|^note\b"),
    ("statements", r"balance sheets?|statements? of (operations|income|earnings|cash flows|financial position|"
                   r"comprehensive|changes in|stockholders|shareholders)|income statement"),
    ("business", r"^item 1[\.\:]|business overview"),
    ("other", r"independent (registered )?(public )?(accounting|auditor)|auditor.s report|signatures|exhibits"),
]


@dataclass
class Chunk:
    id: int
    text: str
    section: str
    section_type: str
    page_start: int
    page_end: int


def load_blocks(pdf_path, ocr_pages=()):
    doc = pymupdf.open(pdf_path)
    ocr_pages = set(ocr_pages or ())
    blocks, size_chars = [], Counter()
    for pno, page in enumerate(doc):
        for b in page.get_text("dict")["blocks"]:
            if b.get("type") != 0:
                continue
            texts, sizes, bolds = [], [], []
            for l in b["lines"]:
                t = "".join(s["text"] for s in l["spans"]).strip()
                if not t or ((pno + 1) in ocr_pages and ocr_noise_line(t)):
                    continue
                texts.append(t)
                for sp in l["spans"]:
                    if sp["text"].strip():
                        sizes.append(round(sp["size"], 1))
                        bolds.append(bool(sp["flags"] & 16) or "bold" in sp["font"].lower())
                        size_chars[round(sp["size"], 1)] += len(sp["text"])
            if texts:
                joined = re.sub(r"([A-Za-z])-\s+([a-z])", r"\1\2", " ".join(texts))
                blocks.append(dict(page=pno + 1, text=re.sub(r"\s+", " ", joined).strip(),
                                   size=max(sizes), bold=all(bolds), nlines=len(texts), ocr=(pno + 1) in ocr_pages))
    return blocks, (size_chars.most_common(1)[0][0] if size_chars else 10.0), len(doc)


def ocr_noise_line(line):
    l = line.strip(); low = l.lower()
    if re.match(r"^\(?in (thousands|millions|billions)", low) or re.match(r"^(fiscal )?years? ended\b", low) and len(l) < 60:
        return True
    if re.match(r"^%\s*of\b", low) and len(l) < 60:
        return True
    if low.startswith("$ change") or l.split().count("$") >= 2:
        return True
    plain = re.sub(r"(\d)\s?%", r"\1", l)
    row = parse_line(plain, 0)
    return bool(row and len(row.values) >= 2) or numeric_ratio(plain) > 0.5


def drop_repeated(blocks, n_pages):
    seen = defaultdict(set); key = lambda t: re.sub(r"\d+", "#", t.lower())
    for b in blocks: seen[key(b["text"])].add(b["page"])
    cutoff = max(3, int(0.3 * n_pages))
    return [b for b in blocks if not re.fullmatch(r"\d{1,3}", b["text"])
            and not (len(b["text"]) < 120 and len(seen[key(b["text"])]) >= cutoff)]


def numeric_ratio(text):
    toks = text.split()
    return sum(parse_number(t) is not None for t in toks) / len(toks) if toks else 0.0


def is_table_artifact(text):
    if re.fullmatch(r"\(.{0,60}\)", text.strip()): return True
    row = parse_line(text, 0)
    return bool(row and len(row.values) >= 2) or numeric_ratio(text) > 0.5


_CAP_STOP = {"and", "of", "the", "in", "for", "to", "a", "an", "on", "or", "with", "by", "at", "from"}


def ocr_heading(t):
    if len(t) > 90 or t[0] in "*-•·" or t.endswith((".", ",", ";", ":")) or not t[0].isupper(): return False
    words = re.findall(r"[A-Za-z][A-Za-z'’&-]*", t)
    if not 1 <= len(words) <= 10: return False
    sig = [w for w in words if w.lower() not in _CAP_STOP]
    return bool(sig) and sum(w[0].isupper() for w in sig) / len(sig) >= 0.7


def is_heading(b, body):
    t = b["text"]
    if len(t) > 110 or b["nlines"] > 2 or numeric_ratio(t) > 0.3: return False
    if HEADING_RE.match(t):
        return t[0].isupper() and (not t.endswith((".", ",", ";")) or bool(re.fullmatch(r"(?i)item\s+\d+[a-c]?\.", t)))
    if b.get("ocr"): return b["nlines"] == 1 and ocr_heading(t)
    if b["size"] >= body * 1.15 and not t.endswith((".", ",")): return True
    return b["bold"] and len(t) <= 80 and not t.endswith((".", ",", ":")) and b["size"] >= body * 0.95


def section_type_for(heading, current):
    for name, pat in SECTION_TYPES:
        if re.search(pat, heading, re.I): return name
    if current in ("statements", "notes") and re.match(r"^\d{1,2}\.\s+[A-Za-z]", heading): return "notes"
    return current


def split_section(paras, max_chars, min_chars):
    out, buf, size = [], [], 0
    for text, pg in paras:
        pieces = [text] if len(text) <= max_chars else re.split(r"(?<=[.!?])\s+", text)
        for piece in pieces:
            if size + len(piece) + 1 > max_chars and buf:
                out.append(buf); buf, size = [], 0
            buf.append((piece, pg)); size += len(piece) + 1
    if buf: out.append(buf)
    if len(out) > 1 and sum(len(t) + 1 for t, _ in out[-1]) < min_chars: out[-2].extend(out.pop())
    return out


def build_chunks(pdf_path, max_chars=None, min_chars=None, ocr_pages=None):
    max_chars = max_chars or CFG["chunk_max_chars"]; min_chars = min_chars or CFG["chunk_min_chars"]
    ocr = set(ocr_pages or ()); blocks, body, n_pages = load_blocks(pdf_path, ocr_pages); blocks = drop_repeated(blocks, n_pages)
    sections, cur = [], dict(title="Front matter", type="other", paras=[])
    for b in blocks:
        if is_heading(b, body):
            if cur["paras"]: sections.append(cur)
            cur = dict(title=b["text"], type=section_type_for(b["text"], cur["type"]), paras=[])
        elif not is_table_artifact(b["text"]): cur["paras"].append((b["text"], b["page"]))
    if cur["paras"]: sections.append(cur)
    chunks = []
    for sec in sections:
        for piece in split_section(sec["paras"], max_chars, min_chars):
            text = "\n".join(t for t, _ in piece)
            if len(text) < 40 or re.search(r"\.{4,}", text): continue
            pgs = [pg for _, pg in piece]
            if ocr and all(pg in ocr for pg in pgs) and not re.search(r"[A-Za-z0-9\)]\.(\s|$)", text): continue
            chunks.append(Chunk(len(chunks), text, sec["title"], sec["type"], min(pgs), max(pgs)))
    return chunks


class Embedder:
    """Dense text embedder using local SentenceTransformer, or Gemini Embeddings API on low-RAM hosts."""
    def __init__(self, model_name=None):
        try:
            from sentence_transformers import SentenceTransformer
            self.backend = "sentence_transformers"
            self.name = model_name or CFG["embed_model"]
            self.model = SentenceTransformer(self.name)
            self.is_bge = "bge" in self.name.lower()
            return
        except ModuleNotFoundError as st_err:
            api_key = os.environ.get("GEMINI_API_KEY")
            if not api_key:
                raise st_err
            from google import genai
            self.backend = "gemini"
            self.name = model_name or os.environ.get("FORTE_EMBED_MODEL") or CFG.get("gemini_embed_model", "gemini-embedding-001")
            self.client = genai.Client(api_key=api_key)
            self.is_bge = False

    def _embed_gemini(self, texts, task_type):
        import time
        from google.genai import types
        vecs = []
        for i in range(0, len(texts), 90):
            batch = texts[i:i + 90]
            for attempt in range(3):
                try:
                    resp = self.client.models.embed_content(
                        model=self.name,
                        contents=batch,
                        config=types.EmbedContentConfig(task_type=task_type),
                    )
                    break
                except Exception as e:
                    msg = str(e)
                    if "not found" in msg.lower() and self.name != "text-embedding-004":
                        self.name = "text-embedding-004"
                        continue
                    if ("429" in msg or "RESOURCE_EXHAUSTED" in msg) and attempt < 2:
                        m = re.search(r"retry in (\d+(?:\.\d+)?)s|retryDelay['\"]?:\s*['\"](\d+(?:\.\d+)?)s", msg, re.I)
                        delay = float(m.group(1) or m.group(2)) + 2.0 if m else 61.0
                        time.sleep(max(5.0, min(delay, 70.0)))
                        continue
                    raise
            vecs.extend(e.values for e in resp.embeddings)
        arr = np.asarray(vecs, dtype="float32")
        if arr.ndim == 2 and len(arr):
            norms = np.linalg.norm(arr, axis=1, keepdims=True)
            arr = arr / np.where(norms > 0, norms, 1.0)
        return arr

    def encode_docs(self, texts):
        if not texts:
            return np.zeros((0, 0), dtype="float32")
        if self.backend == "gemini":
            return self._embed_gemini(list(texts), "RETRIEVAL_DOCUMENT")
        return np.asarray(self.model.encode(texts, normalize_embeddings=True, batch_size=32, show_progress_bar=False), dtype="float32")

    def encode_query(self, q):
        if self.backend == "gemini":
            return self._embed_gemini([q], "RETRIEVAL_QUERY")[0]
        if self.is_bge:
            q = "Represent this sentence for searching relevant passages: " + q
        return self.encode_docs([q])[0]


_TITLE_STOP = {"the", "of", "and", "in", "for", "to", "a", "an", "total", "net", "consolidated"}
_TITLE_EXTRA_OK = {"recognition", "policy", "policies", "accounting"}
_TITLE_EXTRA_BAD = {"cost", "other", "provision", "tax", "deferred"}

def _stem(w): return w[:-1] if len(w) > 3 and w.endswith("s") else w
def label_tokens(text): return frozenset(_stem(w) for w in re.findall(r"[a-z]+", (text or "").lower()) if w not in _TITLE_STOP)
def title_matches(label_toks, title_toks):
    if not label_toks or not title_toks or not label_toks <= title_toks or len(title_toks) > 8: return False
    extra = title_toks - label_toks
    return len(extra) <= 2 and not extra & {_stem(w) for w in _TITLE_EXTRA_OK | _TITLE_EXTRA_BAD}

_RAG_STOP = set("the a an and or of to in for from by with as at is are was were be been being this that these those our we it its fiscal year years compared due primarily total net change changed increase increased decrease decreased why reasons factors affecting".split())
def _rag_terms(text): return [_stem(w) for w in re.findall(r"[a-z][a-z0-9'-]+", (text or "").lower()) if w not in _RAG_STOP and len(w) > 2]
def _rag_bm25_tokens(text):
    """Unigrams plus adjacent bigrams ('operating_income', 'cost_sales') so BM25 rewards exact financial phrases."""
    toks = _rag_terms(text)
    if len(toks) < 2:
        return toks
    return toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
def _rag_terms_split(text):
    """_rag_terms plus the parts of hyphenated words ('stock-based' also gives 'stock' and 'based'). Used only by the wording/grounding check, so a
    quote that says 'stock-based compensation' supports an explanation that says 'stock compensation'. Retrieval keeps using _rag_terms unchanged."""
    out=list(_rag_terms(text))
    for t in list(out):
        if "-" in t:
            for part in t.split("-"):
                part=_stem(part)
                if len(part)>2 and part not in _RAG_STOP and part not in out: out.append(part)
    return out
def _inflections(w):
    """Plain inflected forms of a word (increases/increased/increasing -> increase), so the exempt-word list also covers its inflections."""
    w=(w or "").lower(); f={w}
    if w.endswith("ies") and len(w)>5: f.add(w[:-3]+"y")
    if w.endswith("es") and len(w)>4: f.add(w[:-2]); f.add(w[:-1])
    if w.endswith("s") and len(w)>4: f.add(w[:-1])
    if w.endswith("ed") and len(w)>4: f.add(w[:-2]); f.add(w[:-1])
    if w.endswith("ing") and len(w)>5: f.add(w[:-3]); f.add(w[:-3]+"e")
    return f

class _NumpyIndexFlatIP:
    """Drop-in inner-product search fallback when faiss is unavailable."""
    def __init__(self, dim):
        self.dim = dim
        self._vecs = None

    def add(self, vecs):
        arr = np.asarray(vecs, dtype="float32")
        self._vecs = arr if self._vecs is None else np.vstack([self._vecs, arr])

    def search(self, queries, k):
        if self._vecs is None or not len(self._vecs):
            n = len(queries)
            return np.full((n, 0), -1.0, dtype="float32"), np.full((n, 0), -1, dtype="int64")
        q = np.asarray(queries, dtype="float32")
        scores = q @ self._vecs.T
        k_eff = min(int(k), self._vecs.shape[0])
        idx = np.argsort(-scores, axis=1)[:, :k_eff]
        dist = np.take_along_axis(scores, idx, axis=1)
        return dist.astype("float32"), idx.astype("int64")


class RagIndex:
    """Hybrid dense + BM25 index. Dense remains BGE/FAISS (or NumPy fallback); BM25 rescues exact financial terminology."""
    def __init__(self, chunks, embedder):
        if not chunks: raise ValueError("No text chunks were produced from this PDF.")
        self.chunks, self.embedder = chunks, embedder
        self.embed_error = None
        if embedder is not None:
            try:
                vecs = embedder.encode_docs([f"{c.section}. {c.text}" for c in chunks])
                self.index = faiss.IndexFlatIP(vecs.shape[1]) if faiss is not None else _NumpyIndexFlatIP(vecs.shape[1])
                self.index.add(vecs)
            except Exception as e:
                self.embed_error = "Gemini embedding quota exceeded (free tier 100 req/min)" if "RESOURCE_EXHAUSTED" in str(e) or "429" in str(e) else str(e)
                self.index = None
                self.embedder = None
        else:
            self.index = None
        self._title_toks = [label_tokens(c.section) for c in chunks]
        self._terms = [_rag_bm25_tokens(c.section + " " + c.text) for c in chunks]
        self._tf = [Counter(t) for t in self._terms]; self._dl = [len(t) for t in self._terms]
        self._avgdl = sum(self._dl) / max(len(self._dl), 1); df = Counter()
        for terms in self._terms: df.update(set(terms))
        n = len(chunks); self._idf = {t: math.log(1 + (n - d + .5) / (d + .5)) for t, d in df.items()}
        # passage windows (3 sentences, stride 2): a causal sentence inside a long chunk is otherwise diluted by everything around it
        self._win = []
        for i, c in (enumerate(chunks) if CFG.get("rag_window_weight", 0.0) else ()):
            sents = [x for x in re.split(r"(?<=[.!?])\s+(?=[A-Z(])", re.sub(r"\s+", " ", c.text)) if x.strip()]
            if len(sents) < 4: continue
            for a in range(0, len(sents), 2):
                terms = _rag_bm25_tokens(" ".join(sents[a:a + 3]))
                if terms: self._win.append((i, Counter(terms), len(terms)))
        self._win_avg = sum(w[2] for w in self._win) / max(len(self._win), 1)

    def _win_scores(self, q, restrict=None):
        """Best 3-sentence window BM25 per chunk, scaled 0..1 over the whole report."""
        terms = _rag_bm25_tokens(q); best = {}
        for i, tf, dl in self._win:
            if restrict is not None and i not in restrict:
                continue
            score = 0.0
            for t in terms:
                f = tf.get(t, 0)
                if f: score += self._idf.get(t, 0.0) * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * dl / max(self._win_avg, 1)))
            if score > best.get(i, 0.0): best[i] = score
        mx = max(best.values(), default=0.0)
        return {i: v / mx for i, v in best.items()} if mx > 0 else {}

    def _bm25(self, terms, i):
        dl = self._dl[i] or 1; tf = self._tf[i]; score = 0.0
        for t in terms:
            f = tf.get(t, 0)
            if f:
                score += self._idf.get(t, 0.0) * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * dl / max(self._avgdl, 1)))
        return score

    narrative_ids = None
    statement_page = None
    _CAUSAL = re.compile(r"\b(due to|driven by|mainly|impacted by|as a result|primarily|attributable to|resulting from|reflect(?:s|ed|ing)?|compared (?:with|to)|increase[ds]? (?:by|of)|decrease[ds]? (?:by|of)|declin(?:e|ed)|higher|lower|because)\b", re.I)

    _NONFIN = re.compile(r"sustainab|emission|carbon|climate|diversity|biodivers|human rights|remuneration|governance|audit committee|board of directors|greenhouse|renewable|recycl|whistle|gender|training hours|esg\b|waste\b|water\b|scope [123]\b|\bghg\b|\bco2|tonnes|\btarget \d|science.based", re.I)

    def set_narrative(self, statement_page):
        """Management-review style text: passages before the financial statements that use causal wording and give figures. Used only for a second look
        when the first retrieval left the model without an explanation (works for report layouts our section typing does not recognise)."""
        self.statement_page = statement_page or None
        if not statement_page: self.narrative_ids = None; return 0
        ids = [i for i, c in enumerate(self.chunks) if c.page_end < statement_page and c.section_type not in ("risk", "notes")
               and self._CAUSAL.search(c.text) and len(re.findall(r"\d[\d,.]*", c.text)) >= 3
               and len(self._NONFIN.findall(c.section + " " + c.text)) < 2]
        self.narrative_ids = set(ids) if ids else None
        return len(ids)

    def search(self, query, k=None, prefer=("mdna", "notes"), bonus=0.05, label=None, title_bonus=0.08,
               anchors=None, anchor_bonus=0.10, restrict=None):
        k = k or CFG["top_k"]; queries = [query] if isinstance(query, str) else list(query); dense = {}; bm = {}; wn = {}
        ww = CFG.get("rag_window_weight", 0.0)
        cand_ids = [i for i in range(len(self.chunks)) if restrict is None or i in restrict]
        for q in queries:
            if self.index is not None and self.embedder is not None:
                try:
                    v = np.asarray(self.embedder.encode_query(q), dtype="float32").reshape(1, -1)
                    D, I = self.index.search(v, len(self.chunks))
                    for d, i in zip(D[0], I[0]):
                        if i >= 0: dense[int(i)] = max(dense.get(int(i), -9.0), float(d))
                except Exception:
                    pass
            q_terms = _rag_bm25_tokens(q)
            raw = [(i, self._bm25(q_terms, i)) for i in cand_ids]
            mx = max((val for _, val in raw), default=0.0)
            if mx > 0:
                for i, val in raw: bm[i] = max(bm.get(i, 0.0), val / mx)
            if ww:
                for i, val in self._win_scores(q, restrict=restrict).items(): wn[i] = max(wn.get(i, 0.0), val)
        lt = label_tokens(label) if label else None; scored = []
        for i in cand_ids:
            c = self.chunks[i]
            if self.index is not None and dense:
                d = dense.get(i, -1.0); d01 = max(0.0, min(1.0, (d + 1.0) / 2.0))
                sc = CFG.get("rag_dense_weight", .72) * d01 + CFG.get("rag_bm25_weight", .28) * bm.get(i, 0.0) + ww * wn.get(i, 0.0)
            else:
                sc = bm.get(i, 0.0) + ww * wn.get(i, 0.0)
            if c.section_type in prefer: sc += bonus
            if lt and title_matches(lt, self._title_toks[i]): sc += title_bonus
            for pats in (anchors or ()):
                if any(p.search(c.text) for p in pats): sc += anchor_bonus
            scored.append((sc, i))
        scored.sort(key=lambda t: (-t[0], t[1]))
        return [(self.chunks[i], sc) for sc, i in scored[:k]]


MOVEMENT_FIELDS = {
    "revenue": ("revenue", 0), "cogs": ("cost of revenue", 0), "sales_marketing": ("sales and marketing", 0),
    "research_development": ("research and development", 0), "general_admin": ("general and administrative", 0),
    "sga": ("selling, general and administrative", 0), "net_income": ("net income", 1),
    "operating_income": ("operating income", 1), "cash": ("cash and cash equivalents", 1),
    "total_assets": ("total assets", 2), "total_liabilities": ("total liabilities", 2)}
DISCLAIMER = "Suggestion for human review - not a verified fact."

def display_label(field, prov=None):
    lab = _display_label(field, prov); return lab[:1].upper() + lab[1:]

def _display_label(field, prov=None):
    raw = ((prov or {}).get(field) or {}).get("label") or ""; raw = re.sub(r"\(.*?\)", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip(" .:,-"); raw = re.sub(r"[^A-Za-z0-9]+$", "", raw)
    if not raw or raw.lower() == "derived": return MOVEMENT_FIELDS[field][0]
    if field == "net_income" and "comprehensive" in raw.lower(): return MOVEMENT_FIELDS[field][0]
    raw = re.sub(r"\s+", " ", re.sub(r"\s*/\s*(?=\s|$)", " ", raw)).strip(); n = norm_label(raw)
    syns = [norm_label(x) for x in FIELDS.get(field, (None, []))[1]]
    if n in syns: return raw
    hit = process.extractOne(n, syns, scorer=fuzz.ratio, score_cutoff=85) if syns else None
    if hit: return hit[0]
    return raw if len(raw) <= 60 else MOVEMENT_FIELDS[field][0]


def detect_movements(fin, threshold=None, top_n=None, prov=None):
    threshold = CFG["movement_threshold"] if threshold is None else threshold; top_n = top_n or CFG["max_movements"]
    years = sorted({y for f in fin.values() for y in f}, reverse=True)
    if len(years) < 2: return []
    cur, prev = years[0], years[1]; moves = []
    for f, (_, tier) in MOVEMENT_FIELDS.items():
        c, p = fin.get(f, {}).get(cur), fin.get(f, {}).get(prev)
        if c is None or p in (None, 0): continue
        if (prov or {}).get(f, {}).get("method") == "approx-ebit": continue
        label = display_label(f, prov); loss = f in ("net_income", "operating_income") and c < 0 and p < 0; swing = None
        if f in ("net_income", "operating_income") and c * p < 0: swing = "loss to profit" if c > 0 else "profit to loss"
        if loss:
            pct = (abs(c) - abs(p)) / abs(p)
            if "loss" not in label.lower(): label = "Net loss" if f == "net_income" else "Operating loss"
        else: pct = (c - p) / abs(p)
        thr = threshold if tier > 0 else min(threshold, CFG["driver_threshold"])
        if abs(pct) >= thr:
            moves.append(dict(field=f, label=label, tier=tier, current_year=cur, prior_year=prev, current=c, prior=p,
                              change_pct=pct, direction="increase" if pct > 0 else "decrease", loss=loss, swing=swing,
                              **(dict(note="includes non-controlling interests; the report's commentary may discuss net income attributable to the parent instead - if that is what the passages explain, answer with evidence='partial' and say the bases differ")
                                 if f == "net_income" and re.search(r"consolidated|including non-?controlling", label, re.I) else {})))
    return sorted(moves, key=lambda m: (m["tier"], m["field"] != "revenue", -abs(m["change_pct"])))[:top_n]


def move_text(m, digits=1): return m.get("swing") or f"{m['change_pct']:+.{digits}%}"
def movement_query(m):
    lab=m["label"].lower(); return f"Why did {lab} {m['direction']} in fiscal {m['current_year']} compared with fiscal {m['prior_year']}? Reasons, drivers and factors affecting {lab}."

MOVEMENT_HINTS = {
    "revenue": "revenue net revenue net sales turnover organic growth subscription services customers price volume mix acquisition currency",
    "cogs": "cost of revenue cost of sales cost of goods sold hosting subcontractor raw materials input costs volume mix gross profit",
    "general_admin": "general and administrative expenses administrative costs personnel headcount professional fees stock-based compensation overhead",
    "sales_marketing": "sales and marketing selling and distribution advertising marketing spend headcount commissions customer acquisition",
    "research_development": "research and development technology engineering headcount product development capitalized software",
    "sga": "selling general and administrative expenses administrative costs marketing overhead personnel",
    "net_income": "net income net loss net profit profit for the year operating profit operating loss other income interest expense finance costs income tax expense special items",
    "operating_income": "operating income operating profit operating loss EBIT gross profit operating expenses impairment restructuring depreciation",
    "cash": "cash and cash equivalents restricted cash net cash flow free cash flow operating activities investing activities financing activities dividends debt repayment capex",
    "total_assets": "total assets goodwill intangible assets property plant equipment acquisition disposal working capital receivables inventory cash impairment",
    "total_liabilities": "total liabilities borrowings debt repayment bonds lease liabilities payables deferred tax acquisition divestiture",
}

def movement_queries(m):
    lab=m["label"].lower(); verb="increased" if m["direction"]=="increase" else "decreased"
    qs=[movement_query(m), f"{lab} {verb} primarily due to driven by", f"{lab} {verb} drivers components reconciliation"]
    if m["field"] in MOVEMENT_HINTS: qs.append(f"{lab} {verb}: {MOVEMENT_HINTS[m['field']]}")
    return qs

SYSTEM_PROMPT = (
    "You assist financial auditors. Explain one financial movement using ONLY the numbered annual-report passages. "
    "Never use outside knowledge or infer a cause not stated in the evidence. Return JSON with keys: evidence "
    "('sufficient','partial','insufficient'), explanation (1-3 cautious sentences), supporting_quotes (array of 1-3 "
    "objects, each with quote copied EXACTLY from one passage and passage_id integer), support_level "
    "('full','partial','indirect','no'), and unexplained_part (string or empty). For backward compatibility you may also "
    "return supporting_quote/passage_id, but supporting_quotes is preferred. A quote must itself state a driver, cause, "
    "component, or reconciliation relevant to this metric; a real quote about a different metric is not enough. Totals may "
    "be explained by several direct components, using separate quotes. If the evidence covers only part of the movement, "
    "or the report discusses a different basis (for example cash including restricted cash versus balance-sheet cash and "
    "cash equivalents), set evidence='partial', explain the basis difference, and populate unexplained_part. Do not silently "
    "equate unlike bases. The explanation may use only facts/terms/numbers stated in the selected quotes or in the movement "
    "stated above (call it 'the stated movement', never 'the user'). If no passage states a relevant cause, return evidence='insufficient' with empty explanation/quotes.")


def _scaled_forms(*vals):
    """The stated movement's own figures (prior, current, change) written the ways a reader would: in full, thousands, millions, billions, rounded to 0-2 decimals.
    Re-expressing the movement's own figures is not 'the model's arithmetic', so these count as allowed numbers."""
    out=[]
    for v in vals:
        a=abs(v)
        for div in (1,1e3,1e6,1e9,1e12):
            x=a/div
            if x>=0.05: out+= [f"{x:,.0f}",f"{x:,.1f}",f"{x:,.2f}",f"{x:.1f}"]
    return " ".join(out)

def _money(v):
    a=abs(v); n,u=(a/1e12,"T") if a>=1e12 else (a/1e9,"B") if a>=1e9 else (a/1e6,"M") if a>=1e6 else (a/1e3,"K") if a>=1e3 else (a,"")
    return f"{'-' if v < 0 else ''}{n:,.1f}{u}"

def format_passages(hits): return "\n\n".join(f"[P{i}] (section: {c.section}; page {c.page_start})\n{c.text}" for i,(c,_) in enumerate(hits,1))
def _parse_json(raw):
    raw=re.sub(r"^```(?:json)?|```$", "", (raw or "").strip(), flags=re.M).strip(); a,b=raw.find("{"),raw.rfind("}")
    try: return json.loads(raw[a:b+1])
    except Exception: return None

def _norm_text(s):
    s=(s.lower().replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("–", "-").replace("—", "-"))
    return re.sub(r"\s+", " ", s).strip(" .,;:'\"")

def verify_quote(quote, hits, passage_id=None):
    if not quote or len(quote.split()) < 4: return "unverified", None
    frags=[_norm_text(f) for f in re.split(r"\.\.\.|…", quote) if len(f.split())>=3]
    if not frags: return "unverified", None
    order=list(range(len(hits)))
    if passage_id and 1<=passage_id<=len(hits): order.remove(passage_id-1); order.insert(0,passage_id-1)
    for idx in order:
        body=_norm_text(hits[idx][0].text)
        if all(f in body for f in frags): return ("verified" if passage_id and idx==passage_id-1 else "verified-other-passage"),idx
    squash=lambda t: re.sub(r"[^a-z0-9]", "", t); sf=[squash(f) for f in frags]
    for idx in order:
        body=squash(_norm_text(hits[idx][0].text))
        if all(f and f in body for f in sf): return "verified-loose",idx
    return "unverified",None

_PLAIN=str.maketrans({"’":"'","‘":"'","“":'"',"”":'"',"–":"-","—":"-"})
def snap_quote(quote,hits,min_score=88):
    qwords=quote.split()
    if len(qwords)<6: return None
    q=re.sub(r"\s+"," ",quote).strip().lower().translate(_PLAIN)
    nums=[re.sub(r"[,\s]","",n) for n in re.findall(r"\d[\d,.]*\d|\d",q)]
    best=None
    for idx,(c,_) in enumerate(hits):
        flat=re.sub(r"\s+"," ",c.text); low=flat.lower().translate(_PLAIN); al=fuzz.partial_ratio_alignment(q,low)
        if al and al.score>=min_score and (best is None or al.score>best[0]):
            a,b=al.dest_start,al.dest_end
            while a>0 and flat[a-1]!=" ": a-=1
            first=q.split()[0]; kk=low.rfind(first,max(0,a-len(first)-3),a+1); a=kk if kk>=0 else a
            me=re.search(r"[.!?](?=\s|$)",flat[b:]); b=b+me.end() if me and me.end()<=220 else b
            while b<len(flat) and flat[b]!=" ": b+=1
            text=flat[a:b].strip()
            t_flat=re.sub(r",(?=\d)","",text.lower())
            if all(n in t_flat for n in nums): best=(al.score,text,idx)
    return (best[1],best[2]) if best else None

def unsupported_numbers(explanation,hits,extra_text=""):
    grab=lambda t:[float(x.replace(",","")) for x in re.findall(r"\d[\d,]*\.?\d*",t) if x.replace(",","").replace(".","").isdigit()]
    hit_nums=grab(" ".join(c.text for c,_ in hits))
    allowed=set(hit_nums+grab(extra_text))
    # Also allow whole-number / 1-decimal rounded or scaled forms (x1000 / /1000) of figures present in the verified quotes
    extra_allowed=set()
    for v in hit_nums:
        extra_allowed.update((round(v), round(v, 1)))
        if v >= 1000:
            extra_allowed.update((round(v / 1000.0, 1), round(v / 1000.0, 2), round(v / 1e6, 1), round(v / 1e6, 2)))
    allowed.update(extra_allowed)
    bad=[]
    for x in grab(explanation):
        if not any(abs(x-y)<=max(0.0501, 0.005*abs(y)) for y in allowed): bad.append(x)
    return sorted(set(bad))

def groq_llm(api_key,model=None):
    from groq import Groq
    client=Groq(api_key=api_key); model=model or CFG["groq_model"]
    def call(system,user):
        json_mode=True
        for attempt in range(5):
            try:
                kw=dict(response_format={"type":"json_object"}) if json_mode else {}
                r=client.chat.completions.create(model=model,temperature=0,**kw,messages=[{"role":"system","content":system},{"role":"user","content":user}])
                return r.choices[0].message.content
            except Exception as e:
                msg=str(e).lower()
                if attempt<4 and "json_validate_failed" in msg: json_mode=attempt<1; continue
                if attempt<4 and ("429" in msg or "rate limit" in msg or "rate_limit" in msg):
                    mm=re.search(r"try again in (\d+(?:\.\d+)?)\s*(ms|s|m)\b",msg); wait=float(mm.group(1))*{"ms":.001,"s":1,"m":60}[mm.group(2)] if mm else 15
                    time.sleep(min(wait+1,45)); continue
                raise
    call.max_context_chars = CFG.get("groq_ctx_chars", 22000)
    return call

def _discover_gemini_models(client):
    """Query the Gemini API for currently active text-generation models, preferring flash models."""
    skip = ("embedding", "imagen", "veo", "tts", "audio", "robotics", "aqa", "learnlm")
    found = []
    try:
        for m in client.models.list():
            name = (getattr(m, "name", "") or "").split("/")[-1]
            if not name.startswith("gemini-") or any(s in name.lower() for s in skip):
                continue
            methods = getattr(m, "supported_actions", None) or getattr(m, "supported_generation_methods", None) or ()
            if methods and not any("generatecontent" in str(a).lower() for a in methods):
                continue
            found.append(name)
    except Exception:
        return []
    def _rank(n):
        ver = re.findall(r"(\d+)\.(\d+)", n)
        major, minor = (int(ver[0][0]), int(ver[0][1])) if ver else (0, 0)
        is_flash = 1 if "flash" in n and "lite" not in n else (0.5 if "flash" in n else 0)
        is_latest = 1 if "latest" in n else 0
        return (-is_flash, -major, -minor, is_latest, n)
    return sorted(set(found), key=_rank)

def gemini_llm(api_key,model=None):
    from google import genai
    from google.genai import types
    client=genai.Client(api_key=api_key); model=model or CFG["gemini_model"]; down=set(); discovered=False
    candidates=[]
    for m in (model, CFG.get("gemini_fallback")):
        if m and m not in candidates: candidates.append(m)
    def ask(mdl,system,user):
        r=client.models.generate_content(model=mdl,contents=user,config=types.GenerateContentConfig(system_instruction=system,temperature=0,response_mime_type="application/json")); return r.text
    def transient(msg): return any(k in msg for k in ("429","quota","rate","resource_exhausted","503","500","502","504","unavailable","high demand","overloaded","deadline"))
    def missing_model(msg): return any(k in msg for k in ("404","not_found","not found","is not supported","deprecated"))
    def call(system,user):
        nonlocal discovered
        last=None; idx=0
        while idx < len(candidates):
            mdl=candidates[idx]; idx+=1
            if mdl in down: continue
            for attempt in range(3):
                try: return ask(mdl,system,user)
                except Exception as e:
                    last,msg=e,str(e).lower()
                    if missing_model(msg):
                        for sug in re.findall(r"models/([a-z0-9._-]+)", msg):
                            if sug not in candidates and sug not in down: candidates.append(sug)
                        if not discovered:
                            discovered=True
                            for d_mdl in _discover_gemini_models(client):
                                if d_mdl not in candidates and d_mdl not in down: candidates.append(d_mdl)
                        break
                    if not transient(msg): raise
                    if attempt<2:
                        mm=re.search(r"retry in (\d+(?:\.\d+)?)s",msg); time.sleep(min((float(mm.group(1))+1) if mm else 3*2**attempt,30))
            down.add(mdl); print(f"  (gemini model {mdl} unavailable; trying fallback)")
        if last is None: raise RuntimeError("Gemini unavailable: the model(s) failed earlier in this run; try again later or use Groq")
        raise last
    call.max_context_chars = CFG.get("gemini_ctx_chars", 240000)
    return call

RETRY_NOTE=("\n\nYour previous evidence could not be accepted. Return the same JSON contract, but copy 1-3 quotes EXACTLY from the passages. Each quote must support THIS metric or a direct component/driver. If only part is supported, use evidence='partial'; if none is supported, use 'insufficient'.")
SUPPORT_RETRY=("\n\nThe previous answer used real report text but did not clearly support this metric (or added wording not grounded in the selected quotes). Re-select distinct evidence that explicitly names this metric or a direct driver/component. Do not turn an operating-loss statement into a net-loss statement. Use partial/indirect/insufficient when appropriate.")

def _odd_numbers(expl,verified,hits,numeric_context):
    """Figures in the explanation that neither the quotes (after code adds the report sentence carrying them) nor the stated movement contain."""
    mk=lambda vs:[(Chunk(q["chunk_id"],q["quote"],q["section"],"",q["page"],q["page_end"]),0) for q in vs]
    odd=unsupported_numbers(expl,mk(verified),numeric_context)
    return unsupported_numbers(expl,mk(_cite_numbers(odd,hits,verified)),numeric_context) if odd else odd

NUMBER_RETRY=("\n\nYour previous explanation contained figures that are in neither the quotes nor the stated movement ({nums}); they look like your own arithmetic or rounding. Give the same answer again "
              "using only figures that appear in the quotes or in the stated movement, and delete any calculation of your own. Keep the quotes exact.")

def _level_patterns(v):
    """How a report prints a balance/amount in prose: '$6.1m', '6.1 million', '$1.5bn', '2.3 million', '6,124,875'."""
    a=abs(v); pats=[]
    if a>=1e3: pats.append(rf"(?<![\d,.]){a:,.0f}(?![\d,])")
    for div,words in ((1e9,"billion|bn|b"),(1e6,"million|mn|m"),(1e3,"thousand|k")):
        if a>=div*0.95:
            for nd in (1,2):
                x=f"{a/div:.{nd}f}"
                if nd==2 and x.endswith("0"): continue
                pats.append(rf"(?<![\d.,]){re.escape(x)}\s?(?:{words})\b")
            if a/div>=10: pats.append(rf"(?<![\d.,]){a/div:,.0f}\s?(?:{words})\b")
            break
    return [re.compile(p,re.I) for p in pats]

def movement_anchors(m):
    pct=abs(m["change_pct"])*100; pct_pats=[re.compile(rf"(?<![\d.]){pct:.1f}\s?%")]; delta=abs(m["current"]-m["prior"]); amt=[]
    for div,word in ((1e9,"billion|bn"),(1e6,"million|mn|m")):
        if delta>=div*.05:
            amt.append(rf"(?<![\d.,]){delta/div:.1f}\s?(?:{word})\b")
            if delta>=div*10 or div==1e6 and delta>=5e6: amt.append(rf"(?<![\d.,]){delta/div:,.0f}\s?(?:{word})\b")
    if delta>=1e3: amt.append(rf"(?<![\d,.]){delta/1e3:,.0f}(?![\d,])")
    groups=[pct_pats]
    if amt: groups.append([re.compile(a,re.I) for a in amt])
    for v in (m["current"],m["prior"]):                 # the report often quotes the levels ('revenue reached $6.1m ($4.9m in 2024)'), not the change
        lp=_level_patterns(v)
        if lp: groups.append(lp)
    return groups

_DIRECT = {
 "net_income": ("net income","net loss","net profit","profit for the year","profit for the period","loss for the year","loss for the period","net result","income tax","tax expense","tax provision","operating income","operating loss","other income","other expense","interest expense","interest income","financial items","special items","discontinued operations","net financial"),
 "operating_income": ("operating income","operating loss","gross profit","operating expense","impairment","restructuring"),
 "cash": ("cash and cash equivalents","restricted cash","operating activities","investing activities","financing activities","liquidity","net cash flow","free cash flow","net change in cash","decrease in cash","increase in cash"),
 "total_assets": ("total assets","goodwill","impairment","write-down","acquisition","disposal","divestiture","held for sale","reclassification"),
 "total_liabilities": ("total liabilities","debt","borrowings","lease liabilities","repayment","acquisition","disposal","divestiture","reclassification"),
}

def _quote_specs(data):
    specs=data.get("supporting_quotes") if isinstance(data,dict) else None
    if isinstance(specs,list):
        out=[]
        for x in specs[:CFG.get("rag_max_quotes",3)]:
            if isinstance(x,dict): out.append((str(x.get("quote") or ""), x.get("passage_id") if isinstance(x.get("passage_id"),int) else None))
            elif isinstance(x,str): out.append((x,None))
        if out: return out
    return [(str((data or {}).get("supporting_quote") or ""), (data or {}).get("passage_id") if isinstance((data or {}).get("passage_id"),int) else None)]

def _verify_quotes(data,hits):
    verified=[]; failed=[]
    for quote,pid in _quote_specs(data):
        verdict,idx=verify_quote(quote,hits,pid); model_quote=None
        if not verdict.startswith("verified"):
            snapped=snap_quote(quote,hits)
            if snapped: model_quote=quote; quote,idx,verdict=snapped[0],snapped[1],"verified-snapped"
        if verdict.startswith("verified") and idx is not None:
            c=hits[idx][0]; verified.append(dict(quote=quote,passage_id=idx+1,chunk_id=c.id,page=c.page_start,page_end=c.page_end,section=c.section,verification=verdict,model_quote=model_quote))
        else: failed.append(quote)
    return verified,failed

_CORE_NAMES = {"revenue":("revenue","revenues","sales"),"sales_marketing":("marketing","advertising","selling"),"general_admin":("administrative","administration","general and administrative"),
               "research_development":("research and development","research","development","r&d","r & d"),"cogs":("cost of revenue","cost of sales","cost of goods"),"sga":("selling","administrative","general and administrative")}

def _support_level(m,quotes,explanation=""):
    text=_norm_text(" ".join(q["quote"] for q in quotes)); label=_norm_text(m["label"]); field=m["field"]
    label_words=[w for w in label_tokens(label) if len(w)>2]
    metric_named=bool(label_words) and all(w in text for w in label_words)
    if not metric_named:   # the report may name the line more briefly than the statement does ("revenue" for "Revenue from contracts with customers")
        metric_named=any(re.search(r"\b"+re.escape(_norm_text(x))+r"\b",text) for x in _CORE_NAMES.get(field,()) ) or any(_norm_text(x) in text for x in FIELDS.get(field,("",[]))[1] if len(x)>6)
    direct=[x for x in _DIRECT.get(field,()) if x in text]
    if field=="net_income" and not any(x in text for x in ("net income","net loss","net profit","profit for the year","profit for the period","loss for the year","loss for the period","net result")):
        # Operating result alone is an indirect driver of net income; require another below-operating-line component for partial.
        below=any(x in text for x in ("income tax","tax expense","tax provision","other income","other expense","interest expense","interest income","financial items","special items","discontinued operations","net financial"))
        return "partial" if below else ("indirect" if direct else "no")
    if metric_named or direct: return "full"
    return "no"

def _acronym_words(explanation,quote_text):
    """Words of the explanation that spell out an acronym the quotes use (PPA -> purchase price allocation, NIBD -> net interest bearing debt)."""
    acr={a.lower() for a in re.findall(r"\b[A-Z]{2,6}\b",quote_text or "")}; words=re.findall(r"[a-z]+",(explanation or "").lower()); out=set()
    glue={"of","and","for","the","to","in"}
    for a in acr:
        for i in range(len(words)):
            letters,span,j="",[],i
            while j<len(words) and len(letters)<len(a):
                w=words[j]
                if w in glue and letters: span.append(w); j+=1; continue
                letters+=w[0]; span.append(w); j+=1
            if letters==a: out.update(span)
    return out

_DISCLAIMER_CLAUSE=re.compile(r"\b(?:do(?:es)? not|did not|cannot|can ?not|not (?:fully|explain|explained|detail|detailed|provide|provided|state|stated|given|available|specif)|no (?:passage|evidence|detail|information)|insufficient|unexplained|unclear|incomplete|omitted|missing|lacks?|is not (?:fully )?(?:clear|known))\b",re.I)
_ABOUT_EVIDENCE=re.compile(r"\b(?:passages?|report|text|evidence|quotes?|excerpts?|provided|detail|details|detailed|explain\w*|reconcil\w*|breakdown|disclos\w*|specif\w*|stated|drivers?|causes?)\b",re.I)

def _distinctive_terms_supported(explanation,quotes,m):
    allowed_terms=set(_rag_terms_split(" ".join(q["quote"] for q in quotes)+" "+m["label"])); allowed_terms|={t[:-2]+"y" for t in allowed_terms if t.endswith("ie") and len(t)>5}     # liabilities (stemmed to liabilitie) supports liability
    allowed_roots={_root(t) for t in allowed_terms}
    # Audit-safe check: content words in causal phrases should be present in selected evidence. Common connective/reporting words are exempt.
    exempt=set("report state states says notes noted attributes attributed explains explained change increase decrease movement primarily due driven driver drivers component components compared fiscal year years metric result results part partly reflects reflected reflecting caused cause causes impact impacted included includes including changed declined increased decreased from to by and or while the a an of in for was were is are this that its our with as on which because mainly largely passage passages discuss discusses discussed provide provides provided complete completely numerical reconciliation reconcile reconciles report reports reported evidence selected higher lower greater smaller more less than also however although despite consistent exceeded exceeding exceeds offset partially mostly roughly about approximately widened narrowed grew rose fell declined improved reduced overall total amount amounts level levels period related relating against between both each other such than then there these those their they would could should may might not no along alongside through additionally achieved totaled totalled".split())
    exempt|=_acronym_words(explanation," ".join(q["quote"] for q in quotes))     # 'purchase price allocation' when the quote says PPA
    exempt|=set("annual indicate indicates indicated provided passage passages excerpt excerpts stated detail details detailed fully based change changes changed ending beginning expense".split())    # words about the report itself, not claims about the company
    # A clause that only says what the passages do NOT explain ('the passages do not detail the full reconciliation of all inflows and outflows') claims nothing about the
    # company, so its words need no support in the quotes. Only such disclaimers are skipped; any clause that attributes a cause is still checked.
    clauses=re.split(r"(?<=[.!?])\s+|;\s+|,?\s+(?:but|however|although|while|though)\s+", explanation or "")
    kept=[c for c in clauses if not (_DISCLAIMER_CLAUSE.search(c) and _ABOUT_EVIDENCE.search(c))]
    words=[_stem(w) for w in re.findall(r"[a-z]{5,}", " ".join(kept).lower()) if not (_inflections(w)&exempt)]
    missing=sorted({w for w in words if w not in allowed_terms and _root(w) not in allowed_roots})
    return missing

_SUFFIXES=("ations","ation","ings","ing","ions","ion","ments","ment","ities","ity","ables","able","ively","ive","izers","izer","ises","ise","izes","ize","ers","er","ies","ed","es","s","ly")
_TERM_SYN={"cost":"expense","expense":"expense","expens":"expense","costs":"expense","expenses":"expense","revenue":"sale","revenu":"sale","revenues":"sale","sales":"sale","turnover":"sale",
           "staff":"employee","personnel":"employee","headcount":"employee","workforce":"employee","employee":"employee","employe":"employee","employees":"employee",
           "grew":"increase","growth":"increase","rose":"increase","risen":"increase","increas":"increase","expansion":"increase","expanded":"increase","expand":"increase",
           "fell":"decrease","declined":"decrease","declin":"decrease","decline":"decrease","decreas":"decrease","drop":"decrease","dropped":"decrease","reduction":"decrease","reduced":"decrease","reduc":"decrease"}
def _root(w):
    """Suffix-stripped & UK/US-normalized root used only for the grounding check."""
    w=(w or "").lower().replace("isation","ization").replace("ised","ized").replace("ising","izing").replace("our","or")
    if w in _TERM_SYN: return _TERM_SYN[w]
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w)-len(suf)>=4:
            r=w[:-len(suf)]
            return _TERM_SYN.get(r, r)
    return w

_POINTER=re.compile(r"^(?:read more|see\b|refer\b|for (?:more|further|details)|more (?:details|information))",re.I)

def _cite_terms(missing,hits,verified,max_total=6,anchor=None):
    """Content words the explanation uses that the model's quotes lack: if they occur in a passage the model DID cite, the sentence carrying them is added
    verbatim, by code, as an extra supporting quote. Words that occur in no cited passage stay missing, so invented wording is still caught."""
    out=list(verified); have={q["quote"] for q in out}; cited={q["chunk_id"] for q in verified}; need={_root(w) for w in missing}
    near,far=[],[]
    for idx,(c,_) in enumerate(hits):
        flat=re.sub(r"\s+"," ",c.text)
        for sent in re.split(r"(?<=[.!?])\s+(?=[A-Z(])",flat):
            sent=sent.strip()
            if len(sent.split())>=4 and len(sent)<=420 and sent not in have and not _POINTER.match(sent):
                (near if c.id in cited else far).append((idx,c,sent,{_root(t) for t in _rag_terms_split(sent)}))
    # first the passages the model cited; then, for wording the model took from elsewhere in the commentary (e.g. 'purchase price allocation' for PPA),
    # a sentence anywhere in what it was shown, but only if that one sentence explains at least two of the missing words (a lone coincidental word is not enough)
    if anchor: far=[x for x in far if x[3]&anchor and len(RagIndex._NONFIN.findall(x[2]+" "+x[1].section))<1]     # elsewhere in the report only if the sentence is about this metric and not sustainability text
    for cands,floor in ((near,1),(far,2)):
        while need and len(out)<max_total:
            best=max(cands,key=lambda x:len(need&x[3]),default=None)
            if not best or len(need&best[3])<min(floor,len(need)) or not (need&best[3]): break
            idx,c,sent,roots=best; out.append(dict(quote=sent,passage_id=idx+1,chunk_id=c.id,page=c.page_start,page_end=c.page_end,section=c.section,verification="verified-auto-cited",model_quote=None)); need-=roots; cands.remove(best)
    return out

def _ground_terms(expl,verified,hits,m):
    missing=_distinctive_terms_supported(expl,verified,m)
    if missing:
        anchor={_root(t) for t in _rag_terms(m["label"]+" "+" ".join(_CORE_NAMES.get(m["field"],())))}
        more=_cite_terms(missing,hits,verified,anchor=anchor)
        if len(more)>len(verified): verified=more; missing=_distinctive_terms_supported(expl,verified,m)
    return verified,missing

MAX_LOOSE_TERMS=2   # up to this many ordinary words not in the quotes are only flagged, more means the explanation is withheld

def _cite_numbers(odd,hits,verified,max_total=5):
    """Figures quoted in the explanation but absent from the cited quotes: if they occur in a retrieved passage, that exact sentence is
    added (by code, verbatim) as an extra supporting quote so every number on the dashboard has visible evidence."""
    out=list(verified); have={q["quote"] for q in out}
    for x in odd:
        if len(out)>=max_total: break
        for idx,(c,_) in enumerate(hits):
            flat=re.sub(r"\s+"," ",c.text); hit=None
            for sent in re.split(r"(?<=[.!?])\s+(?=[A-Z(])",flat):
                vals=[float(t.replace(",","")) for t in re.findall(r"\d[\d,]*\.?\d*",sent) if t.replace(",","").replace(".","").isdigit()]
                if any(abs(x-v)<=0.0501 for v in vals) and not _POINTER.match(sent.strip()): hit=sent.strip(); break
            if hit and hit not in have and len(hit.split())>=4 and not _POINTER.match(hit):
                out.append(dict(quote=hit,passage_id=idx+1,chunk_id=c.id,page=c.page_start,page_end=c.page_end,section=c.section,verification="verified-auto-cited",model_quote=None)); have.add(hit); break
    return out

def _basis_partial(m,quotes):
    text=_norm_text(" ".join(q["quote"] for q in quotes)); delta=abs(m["current"]-m["prior"])
    if m["field"]=="net_income" and re.search(r"\bconsolidated\b|\bincluding non-?controlling",_norm_text(m["label"])) and "attributable to" in text and "consolidated net income" not in text:
        return "The evidence discusses net income attributable to the parent company (before non-controlling interests); the movement above is consolidated net income, so the bases differ."
    if m["field"]=="cash" and "restricted cash" in text: return "Evidence uses a cash basis that includes restricted cash; it is not the same basis as the balance-sheet cash-and-cash-equivalents movement."
    if m["field"]=="cash" and re.search(r"cash and cash equivalents (?:increased|decreased) by|net cash flow|net change in cash",text):
        nums=[float(x.replace(",","")) for x in re.findall(r"\$?([\d,]+(?:\.\d+)?)",text) if x.replace(",","").replace(".","").isdigit()]
        if nums and delta and not any(abs(x*sc-delta)<=max(1,.01*delta) for x in nums for sc in (1,1e3,1e6,1e9)):
            return "The report's stated cash increase does not reconcile to the movement being explained; the evidence therefore covers a different basis or only part of the change."
    return ""

def _movement_context(m):
    loss_note=(f"; this is a loss, and the loss {'grew' if m['direction']=='increase' else 'shrank'}" if m.get("loss") else "")
    if m.get("swing"): loss_note=f"; the result swung from a {m['swing'].replace(' to ',' to a ')}"
    return (f"Metric: {m['label']}{' ('+m['note']+')' if m.get('note') else ''}. It moved {m['change_pct']:+.1%} from fiscal {m['prior_year']} to fiscal {m['current_year']} "
            f"({_money(m['prior'])} -> {_money(m['current'])}, a change of {_money(m['current']-m['prior'])}{loss_note}).")

def explain_movement(m,rag,llm_fn=None,_narrative=False,ctx_hits=None,first_data=None,_alone=False):
    """One movement. ctx_hits: the shared commentary passages (context mode); first_data: this movement's answer from the batch call, if any.
    Every check below (quote found in the report, numbers, wording, support level) is identical in both modes."""
    candidate_k=max(CFG.get("rag_candidate_k",18),CFG["top_k"])
    ctx_ids={c.id for c,_ in ctx_hits} if ctx_hits else None
    disp_hits=rag.search(movement_queries(m),k=candidate_k,label=m["label"] if m.get("tier",0)==0 else None,anchors=movement_anchors(m),restrict=(ctx_ids if ctx_ids else (rag.narrative_ids if _narrative else None)))[:CFG["top_k"]]
    hits=ctx_hits if ctx_hits else disp_hits
    rec=dict(metric=m["field"],label=m["label"],current_year=m["current_year"],prior_year=m["prior_year"],change_pct=round(m["change_pct"],6),direction=m["direction"],swing=m.get("swing"),explanation=None,supporting_quote=None,supporting_quotes=[],page=None,section=None,verification="n/a",support_level="no",unexplained_part=None,status="no_llm",disclaimer=DISCLAIMER,retrieved=[dict(chunk_id=c.id,page=c.page_start,section=c.section,score=round(sc,3),preview=c.text[:160].replace("\n"," ")) for c,sc in disp_hits])
    rec["figures"]=dict(prior=m["prior"],current=m["current"],delta=m["current"]-m["prior"])
    if llm_fn is None: return rec
    context=_movement_context(m); numeric_context=context+" "+_scaled_forms(m["prior"],m["current"],m["current"]-m["prior"]); data=None; verified=[]; failed=[]; cur=hits
    def _focus():
        # a retry in context mode: the passages closest to THIS movement plus whatever the first answer cited, not the whole commentary again
        near=rag.search(movement_queries(m),k=max(18,3*CFG["top_k"]),label=m["label"] if m.get("tier",0)==0 else None,anchors=movement_anchors(m),restrict=ctx_ids)
        have={c.id for c,_ in near}; extra=[(c,sc) for c,sc in ctx_hits if c.id in {q["chunk_id"] for q in verified} and c.id not in have]
        return sorted(near+extra,key=lambda t:(t[0].page_start,t[0].id))
    try:
        note=""
        for attempt in range(3):
            if attempt==0 and first_data is not None: data=first_data; cur=hits
            else:
                cur=hits if ctx_hits is None else _focus()
                data=_parse_json(llm_fn(SYSTEM_PROMPT,context+"\n\nPassages:\n"+format_passages(cur)+note))
            rec["llm_response"]=data
            if not data or data.get("evidence") not in ("sufficient","partial"): break
            verified,failed=_verify_quotes(data,cur)
            if failed and attempt<2: rec["retried"]=True; note=RETRY_NOTE; continue
            if not verified: break
            expl=str(data.get("explanation") or ""); verified,missing=_ground_terms(expl,verified,cur,m); support=_support_level(m,verified,expl)
            if (support in ("no","indirect") or len(missing)>MAX_LOOSE_TERMS) and attempt<2:
                rec["retried"]=True; rec["support_retry_reason"]={"support":support,"unsupported_terms":missing}; note=SUPPORT_RETRY; continue
            if attempt<2:      # a figure the model computed or rounded itself ('the remaining DKK 2.3B'): ask once for the same answer without it, instead of withholding everything
                odd0=_odd_numbers(expl,verified,cur,numeric_context)
                if odd0: rec["retried"]=True; rec["number_retry"]=odd0; note=NUMBER_RETRY.format(nums=", ".join(str(x) for x in odd0)); continue
            break
    except Exception as e:
        rec.update(status="llm_error",verification=str(e)[:400]); return rec
    hits=cur
    if not data or data.get("evidence")=="insufficient":
        rec.update(status="insufficient_evidence",verification="n/a")
        if data and ctx_hits is not None and first_data is not None and not _alone and CFG.get("rag_second_look",True):
            # the batch call gave up on this movement: ask about it alone, on the passages closest to it plus the causal commentary (a short prompt is easier to answer than 40k tokens)
            r2=explain_movement(m,rag,llm_fn,ctx_hits=_focus(),_alone=True)
            if r2["status"] not in ("insufficient_evidence","llm_error"): r2["second_look"]=True; r2["from_context"]=True; return r2
            rec["second_look"]="tried"
        if data and ctx_hits is None and not _narrative and CFG.get("rag_second_pass",True) and getattr(rag,"narrative_ids",None):
            first={c.id for c,_ in hits}; h2=rag.search(movement_queries(m),k=candidate_k,anchors=movement_anchors(m),restrict=rag.narrative_ids)[:CFG["top_k"]]
            if {c.id for c,_ in h2}-first:       # a different set of passages: let the model look once more, quotes are verified as usual
                r2=explain_movement(m,rag,llm_fn,_narrative=True)
                if r2["status"] not in ("insufficient_evidence","llm_error"): r2["second_pass"]=True; return r2
                rec["second_pass"]="tried"
        return rec
    if not verified:
        rec.update(status="unverified",verification="quote not found in retrieved text",raw_unverified_explanation=str((data or {}).get("explanation") or "")); return rec
    expl=str(data.get("explanation") or ""); verified,missing=_ground_terms(expl,verified,hits,m); support=_support_level(m,verified,expl)
    odd=unsupported_numbers(expl,[(Chunk(q["chunk_id"],q["quote"],q["section"],"",q["page"],q["page_end"]),0) for q in verified],numeric_context)
    if odd:                                   # a figure the model took from a retrieved passage it did not cite: cite that sentence ourselves
        verified=_cite_numbers(odd,hits,verified)
        verified,missing=_ground_terms(expl,verified,hits,m); support=_support_level(m,verified,expl)
        odd=unsupported_numbers(expl,[(Chunk(q["chunk_id"],q["quote"],q["section"],"",q["page"],q["page_end"]),0) for q in verified],numeric_context)
    if odd:
        rec.update(status="unverified",verification="explanation contains unsupported numbers",raw_unverified_explanation=expl,unsupported_numbers=odd,supporting_quotes=verified); return rec
    if len(missing)>MAX_LOOSE_TERMS:
        rec.update(status="unverified",verification="explanation adds terms not grounded in verified quotes",raw_unverified_explanation=expl,unsupported_terms=missing,supporting_quotes=verified); return rec
    verified=sorted(verified,key=lambda q:(q["verification"]=="verified-auto-cited",not RagIndex._CAUSAL.search(q["quote"])))
    first=verified[0]; basis=_basis_partial(m,verified); requested=str(data.get("evidence") or "sufficient"); unexplained=str(data.get("unexplained_part") or "").strip()
    status="verified"
    if requested=="partial" or support=="partial" or basis: status="partial"; unexplained=unexplained or basis or "The verified evidence supports only part of the movement."
    elif support=="indirect": status="indirect"; unexplained=unexplained or "The evidence is a related driver but does not directly explain the metric movement."
    elif support=="no": status="unverified"
    rec.update(explanation=expl if status!="unverified" else None,supporting_quote=first["quote"],supporting_quotes=verified,page=first["page"],section=first["section"],verification=first["verification"],support_level=support,status=status,unexplained_part=unexplained or None)
    if missing: rec["loose_wording"]=missing
    if any(q.get("model_quote") for q in verified): rec["model_quote"]=[q["model_quote"] for q in verified if q.get("model_quote")]
    return rec


# ---------------------------------------------------------------------------------------------------------------------
# Context mode: the model reads the report's own commentary once and explains every movement from it.
# Retrieval can miss the one paragraph that matters (it sits in a long chunk, or uses other words than the statement line);
# reading the whole management review cannot. Everything the model returns is still checked by code exactly as before.
# ---------------------------------------------------------------------------------------------------------------------
BATCH_SYSTEM = (
    "You assist financial auditors. You get numbered passages from ONE annual report (its management review / directors' report / MD&A text plus the passages "
    "closest to each movement, such as notes on acquisitions or borrowings) and a numbered list of financial movements. For EACH movement find where the REPORT ITSELF "
    "explains it and explain it using ONLY the passages. Never use outside knowledge and never infer a cause the passages do not state. Read all passages: the "
    "explanation of a line is often in a financial review, cash-flow commentary or segment text rather than next to the statement line, and it may use other words "
    "than the statement (profit for the year vs net income, net cash flow vs cash, gross financial debt vs liabilities). Prefer the passage that quantifies the driver.\n"
    "Return JSON: {\"movements\": [ {\"id\": <number from the list>, \"evidence\": \"sufficient\"|\"partial\"|\"insufficient\", \"explanation\": <1-3 cautious sentences>, "
    "\"supporting_quotes\": [1-3 objects {\"quote\": <copied EXACTLY, one whole sentence, from ONE passage>, \"passage_id\": <integer>}], "
    "\"support_level\": \"full\"|\"partial\"|\"indirect\"|\"no\", \"unexplained_part\": <string or empty>} ]}. Include every id exactly once.\n"
    "A quote must itself state a driver, cause, component or reconciliation of THAT movement; a real quote about a different metric is not enough. Totals may be "
    "explained by several direct components, using separate quotes. If the evidence covers only part of the movement, or concerns a different basis (for example "
    "net cash flow or cash including restricted cash versus balance-sheet cash and cash equivalents), set evidence='partial', say so, and fill unexplained_part. "
    "The explanation may use only facts, terms and numbers stated in its quotes or in the movement as listed (call it 'the stated movement', never 'the user'). "
    "If no passage states a relevant cause, use evidence='insufficient' with an empty explanation and no quotes.")

def _ctx_budget(llm_fn):
    return CFG.get("ctx_max_chars") or getattr(llm_fn,"max_context_chars",None) or 100000

def build_context(rag,moves,max_chars,per_move_k=None):
    """Passages sent to the model: the closest passages per movement plus the report's commentary, strictly within max_chars."""
    per_move_k=max(per_move_k or CFG.get("ctx_per_move_k",4),CFG["top_k"]); chunks=rag.chunks; stmt=getattr(rag,"statement_page",None); NF=rag._NONFIN
    pool=set()
    for i,c in enumerate(chunks):
        if c.section_type=="risk" or len(NF.findall(c.section+" "+c.text))>=2 or len(re.findall(r"\d[\d,.]*",c.text))<2: continue
        if c.section_type=="mdna" or (stmt and c.page_end<stmt) or (not stmt and c.section_type in ("business","other")): pool.add(i)
    extras={}
    k_extra=per_move_k if len(pool)>=CFG.get("ctx_min_pool",3) else max(per_move_k*3,CFG["top_k"]*2)
    for m in moves:
        for c,sc in rag.search(movement_queries(m),k=max(k_extra*3,CFG.get("rag_candidate_k",18)),label=m["label"] if m.get("tier",0)==0 else None,anchors=movement_anchors(m))[:k_extra]:
            extras[c.id]=max(sc,extras.get(c.id,0.0))
    chosen_extras=set()
    used_chars=0
    trimmed=False
    for i in sorted(extras,key=lambda idx:-extras[idx]):
        ln=len(chunks[i].text)
        if used_chars+ln>max_chars and chosen_extras:
            trimmed=True
            continue
        chosen_extras.add(i); used_chars+=ln
    room=max(0, max_chars-used_chars)
    rem_pool=[i for i in pool if i not in chosen_extras]
    keep=set(chosen_extras)
    if sum(len(chunks[i].text) for i in rem_pool)<=room:
        keep.update(rem_pool)
    else:
        score={}
        for m in moves:
            for c,sc in rag.search(movement_queries(m),k=len(rem_pool),label=m["label"] if m.get("tier",0)==0 else None,anchors=movement_anchors(m),restrict=set(rem_pool)):
                score[c.id]=max(sc,score.get(c.id,0.0))
        trimmed=True; used_pool=0
        for i in sorted(rem_pool,key=lambda idx:-score.get(idx,0.0)):
            ln=len(chunks[i].text)
            if used_pool+ln>room: continue
            keep.add(i); used_pool+=ln
    ids=sorted(keep,key=lambda i:(chunks[i].page_start,chunks[i].id))
    hits=[(chunks[i],extras.get(i,0.0)) for i in ids]; pgs=[chunks[i].page_start for i in ids]
    return hits,dict(passages=len(ids),chars=sum(len(chunks[i].text) for i in ids),pages=[min(pgs),max(pgs)] if pgs else None,commentary_passages=len(pool),commentary_used=len(keep),
                     trimmed=trimmed,statement_page=stmt,budget=max_chars)

def format_batch_user(hits,moves):
    return ("Passages:\n"+format_passages(hits)+"\n\nMovements to explain (one entry per id in your JSON):\n"+"\n".join(f"{i}. {_movement_context(m)}" for i,m in enumerate(moves,1))
            +"\n\nReturn the JSON object now.")

def _review(recs,moves,rag,llm_fn,fin,ctx_hits,say,prov=None):
    """Second-opinion review of quotes, then component bridges for any totals still unexplained or downgraded."""
    if llm_fn is None or not recs: return None
    note = None
    if CFG.get("rag_judge",True):
        say("4/4 second-opinion review of the quotes...")
        note = judge_all(recs,llm_fn)
    by_field={r["metric"]:r for r in recs}
    if fin and CFG.get("rag_components",True):
        for m,r in zip(moves,recs):
            if m["field"] in ("total_assets","total_liabilities","net_income"):
                say(f"4/4 checking the components of {m['label']}...")
                try: explain_components(r,m,by_field,fin,rag,llm_fn,ctx_hits,prov)
                except Exception as e: r["components_error"]=str(e)[:200]
    return note

GROUNDED_STATUSES = ("verified", "partial", "indirect")

def _debug_record(rec, batch_answer, hits):
    """Why a movement ended without a report-grounded answer: what the model said in the batch call and when asked alone, and how much it was shown."""
    clip = lambda x: (json.dumps(x, default=str)[:900] if x is not None else None)
    return dict(reason=rec.get("verification"), passages_shown=len(hits or []), batch_answer=clip(batch_answer), alone_answer=clip(rec.get("llm_response")),
                unsupported_numbers=rec.get("unsupported_numbers"), unsupported_terms=rec.get("unsupported_terms"), number_retry=rec.get("number_retry"))


def show_failures(result):
    """Raw log for every movement the report did not explain: what the model answered, so a failure can be told apart (model gave up / answer rejected by a check / evidence not shown)."""
    n = 0
    for r in result.get("interpretations") or []:
        d = r.get("debug")
        if not d: continue
        n += 1
        print(f"\n=== {r['label']} {move_text(r)}  status={r['status']}  reason={d.get('reason')}  passages shown={d.get('passages_shown')}")
        for k in ("unsupported_numbers", "unsupported_terms", "number_retry"):
            if d.get(k): print(f"   {k}: {d[k]}")
        print("   batch answer:", d.get("batch_answer")); print("   answer when asked alone:", d.get("alone_answer"))
    if not n: print("Every movement was either explained by the report or has no raw answer to show.")


def explain_all(moves,rag,llm_fn,say=lambda s:None,fin=None,prov=None):
    """All movements of one report. Context mode: one call over the commentary, then each answer is verified on its own (a movement the batch left out or got wrong
    is retried alone on its closest passages). Retrieval mode / no LLM: one retrieval-and-ask per movement as before. Returns (records, context statistics or None)."""
    if llm_fn is None or not moves or CFG.get("rag_mode","context")!="context":
        out=[]
        for i,m in enumerate(moves,1):
            say(f"4/4 explaining movement {i}/{len(moves)}: {m['label']} ({move_text(m,0)})"); out.append(explain_movement(m,rag,llm_fn))
        _review(out,moves,rag,llm_fn,fin,None,say,prov); return out,None
    hits,stats=build_context(rag,moves,_ctx_budget(llm_fn))
    say(f"4/4 reading the report's commentary ({stats['passages']} passages, {stats['chars']:,} characters, pages {stats['pages'][0]}-{stats['pages'][1]}) and explaining {len(moves)} movements..." if stats["pages"] else "4/4 explaining movements...")
    items={}
    try:
        data=_parse_json(llm_fn(BATCH_SYSTEM,format_batch_user(hits,moves)))
        for x in (data or {}).get("movements") or []:
            try: items[int(x.get("id"))]=x
            except Exception: pass
        if not items: stats["batch"]="no usable answer; each movement was asked separately"
    except Exception as e:
        stats["batch"]=f"batch call failed ({str(e)[:160]}); each movement was asked separately"
    out=[]
    for i,m in enumerate(moves,1):
        say(f"4/4 checking movement {i}/{len(moves)}: {m['label']} ({move_text(m,0)})")
        rec=explain_movement(m,rag,llm_fn,ctx_hits=hits,first_data=items.get(i)); rec["from_context"]=True
        if rec.get("status") not in GROUNDED_STATUSES: rec["debug"]=_debug_record(rec,items.get(i),hits)
        out.append(rec)
    note=_review(out,moves,rag,llm_fn,fin,hits,say,prov)
    if note: stats["review"]=note
    return out,stats


# ---------------------------------------------------------------------------------------------------------------------
# v7.3: three additions on top of the report-grounded explanations. None of them touches the extraction.
#   1. Components: a total (assets, liabilities) the report does not explain is explained through its big components, whose own explanations are verified as usual.
#   2. Judge: a second model call reviews, quote by quote, whether the quote states a cause. It can only make a result more cautious, never less.
#   3. Suggestions: a movement the report does not explain gets clearly labelled LLM hypotheses built from the extracted numbers. They are NOT evidence.
# ---------------------------------------------------------------------------------------------------------------------
DISCLAIMER_LLM = ("LLM-generated suggestion based on the reported numbers. It is NOT taken from the report and is not evidence: "
                  "use it only as a pointer for what to check.")
GROUNDED = ("verified", "partial")                       # statuses that count as explained by the report
MOVEMENT_HINTS.update({
    "noncurrent_assets": "goodwill intangible assets property plant and equipment right-of-use assets acquisition of businesses capital expenditure impairment depreciation investments",
    "current_assets_other": "inventories trade receivables other receivables prepayments contract assets current assets",
    "current_assets": "inventories trade receivables other receivables prepayments current assets",
    "current_liabilities": "trade payables current borrowings current portion of debt short-term debt provisions deferred revenue current liabilities",
    "noncurrent_liabilities": "long-term borrowings bonds issued repayment of debt lease liabilities deferred tax provisions pension obligations non-current liabilities",
})
_DIRECT.update({
    "noncurrent_assets": ("non-current assets", "noncurrent assets", "goodwill", "intangible", "property, plant", "right-of-use", "acquisition", "capital expenditure", "impairment", "depreciation", "investment"),
    "current_assets_other": ("receivables", "inventor", "prepayment", "contract assets", "current assets"),
    "current_assets": ("receivables", "inventor", "prepayment", "current assets"),
    "current_liabilities": ("payables", "current liabilities", "borrowings", "short-term", "current portion", "provisions", "deferred revenue"),
    "noncurrent_liabilities": ("non-current liabilities", "noncurrent liabilities", "borrowings", "bonds", "debt", "lease liabilities", "deferred tax", "pension", "repayment"),
})
MOVEMENT_HINTS.update({
    "other_income_net": "other income deductions interest and dividend income foreign exchange gains losses valuation of securities financial items non-operating",
    "income_taxes_and_other": "income taxes effective tax rate tax credits statutory tax rate deferred tax",
})
_DIRECT.update({
    "other_income_net": ("other income", "other expense", "deductions", "foreign currenc", "exchange", "valuation", "securities", "interest", "dividend", "financial items", "non-operating"),
    "income_taxes_and_other": ("income tax", "effective tax", "tax rate", "tax credit", "tax expense", "deferred tax"),
})
_COMP_LABEL = dict(other_income_net="Other income and deductions (below operating profit)", income_taxes_and_other="Income taxes and other (net income minus pre-tax income)", operating_income="Operating income",
                   noncurrent_assets="Non-current assets", current_assets_other="Current assets other than cash", current_assets="Current assets",
                   current_liabilities="Current liabilities", noncurrent_liabilities="Non-current liabilities", cash="Cash and cash equivalents")
_COMP_NOTE = dict(other_income_net="pre-tax income minus operating income", income_taxes_and_other="net income minus pre-tax income, i.e. income taxes and similar items", operating_income="",
                  noncurrent_assets="total assets minus current assets", current_assets_other="current assets minus cash", current_assets="total current assets",
                  current_liabilities="total current liabilities", noncurrent_liabilities="total liabilities minus current liabilities", cash="")


def component_bridge(field, fin, cur, prev, prov=None):
    """Deterministic split of a total into components, from lines the extraction already read. Returns [] when the lines are missing."""
    g = lambda f, y: (fin.get(f) or {}).get(y)
    pair = lambda f: (g(f, cur), g(f, prev))
    ok = lambda p: p[0] is not None and p[1] is not None
    comps = []
    if field == "total_assets":
        ta, tca, cash = pair("total_assets"), pair("total_current_assets"), pair("cash")
        if ok(ta) and ok(tca):
            comps.append(("noncurrent_assets", (ta[0] - tca[0], ta[1] - tca[1])))
            if ok(cash) and cash[0] <= tca[0] and cash[1] <= tca[1]:
                comps += [("cash", cash), ("current_assets_other", (tca[0] - cash[0], tca[1] - cash[1]))]
            else:
                comps.append(("current_assets", tca))
    elif field == "total_liabilities":
        tl, tcl = pair("total_liabilities"), pair("total_current_liabilities")
        if ok(tl) and ok(tcl):
            comps += [("current_liabilities", tcl), ("noncurrent_liabilities", (tl[0] - tcl[0], tl[1] - tcl[1]))]
    elif field == "net_income":
        ni, pt, op = pair("net_income"), pair("pretax_income"), pair("operating_income")
        if ok(ni) and ok(pt) and ok(op) and (prov or {}).get("operating_income", {}).get("method") != "approx-ebit":     # an estimated operating income would make the bridge circular
            comps += [("operating_income", op), ("other_income_net", (pt[0] - op[0], pt[1] - op[1])), ("income_taxes_and_other", (ni[0] - pt[0], ni[1] - pt[1]))]
    out = []
    for f, (c, p) in comps:
        if field != "net_income" and (c < 0 or p < 0): return []                       # an inconsistent split is worse than none (balance sheet only: income lines may be negative)
        out.append(dict(field=f, label=_COMP_LABEL[f], note=_COMP_NOTE[f], current=c, prior=p, delta=c - p, change_pct=((c - p) / abs(p)) if p else None))
    return out


def _grounded_component(rec):
    return rec is not None and rec.get("status") in GROUNDED and rec.get("explanation") and rec.get("supporting_quotes")


def explain_components(parent_rec, parent_m, recs_by_field, fin, rag, llm_fn, ctx_hits=None, prov=None):
    """Attach the numeric bridge to a total; if the report did not explain the total, explain its biggest same-direction components and, when verified
    components carry enough of the movement, compose the parent's answer from them (status 'partial': the rest is stated as unexplained)."""
    bridge = component_bridge(parent_m["field"], fin, parent_m["current_year"], parent_m["prior_year"], prov)
    if not bridge: return
    pdelta = parent_m["current"] - parent_m["prior"]
    for b in bridge: b["share"] = round(b["delta"] / pdelta, 4) if pdelta else None
    parent_rec["bridge"] = [dict(label=b["label"], prior=b["prior"], current=b["current"], delta=b["delta"], share=b["share"]) for b in bridge]
    if not (CFG.get("rag_components", True) and llm_fn and parent_rec.get("status") in ("insufficient_evidence", "unverified", "indirect")): return
    big = [b for b in bridge if b["share"] is not None and b["share"] >= CFG.get("component_min_share", 0.25)]
    big.sort(key=lambda b: -abs(b["delta"])); big = big[:CFG.get("component_max", 2)]
    done = []
    for b in big:
        rec = recs_by_field.get(b["field"])
        if rec is None:
            if not b["prior"]: continue
            cm = dict(field=b["field"], label=b["label"], tier=1 if parent_m["field"] == "net_income" else 2, current_year=parent_m["current_year"], prior_year=parent_m["prior_year"], current=b["current"], prior=b["prior"],
                      change_pct=b["change_pct"], direction="increase" if b["delta"] > 0 else "decrease", loss=False, swing=None, derived=True, note=b["note"])
            try: rec = explain_movement(cm, rag, llm_fn, ctx_hits=ctx_hits, _alone=True)
            except Exception: rec = None
        if _grounded_component(rec): done.append((b, rec))
    parent_rec["components_tried"] = [b["label"] for b in big]
    if not done: return
    cover = min(1.0, sum(b["share"] for b, _ in done))
    parent_rec["components"] = [dict(label=b["label"], delta=b["delta"], share=b["share"], status=r["status"], explanation=r["explanation"], supporting_quotes=r["supporting_quotes"], page=r.get("page")) for b, r in done]
    if cover < CFG.get("component_cover", 0.5): return
    verb = "rose" if pdelta > 0 else "fell"
    parts = [f"{b['label']} {'rose' if b['delta'] > 0 else 'fell'} by {_money(abs(b['delta']))} ({min(b['share'], 1.0):.0%} of the change): {r['explanation'].strip()}" for b, r in done]
    quotes, seen = [], set()
    for _, r in done:
        for q in r["supporting_quotes"]:
            if q["quote"] not in seen: seen.add(q["quote"]); quotes.append(q)
    first = quotes[0]
    if parent_rec.get("status") == "unverified" and parent_rec.get("raw_unverified_explanation") is None: parent_rec["raw_unverified_explanation"] = None
    parent_rec.update(status="partial", explanation=f"{parent_rec['label']} {verb} by {_money(abs(pdelta))}. Explained through its components: " + " ".join(parts),
                      supporting_quote=first["quote"], supporting_quotes=quotes[:5], page=first["page"], section=first["section"], verification="verified-via-components", support_level="partial",
                      unexplained_part=(f"Only the components above are explained by the report ({cover:.0%} of the movement); the remaining {max(0.0, 1 - cover):.0%} is not." if cover < 0.95 else
                                        "Derived from the statement lines: the report explains the component(s) above rather than this total itself."), via_components=True)


# ---------------- judge ----------------
JUDGE_SYSTEM = (
    "You are a strict reviewer for financial auditors. Each item has a financial movement, an explanation written by another assistant, and numbered quotes copied from the annual report. "
    "Judge ONLY from the quotes. For a total (total assets, total liabilities, net income), a quote that states what drove one of its components (borrowings, non-current assets, operating profit, ...) counts as a cause even if it does not name the total; "
    "do not mark an explanation unsupported merely because the quotes never name the total itself. Figures listed as 'computed from the financial statements' (the movement's own prior, current, change and the component changes) were calculated by software from the statements: "
    "never treat them as unsupported claims, and judge only the cause that is attributed. For each quote give its role: 'cause' = it states a driver, reason, component or reconciliation of THIS movement; 'context' = it concerns the metric "
    "(a balance, a definition, a level) but gives no reason for the change; 'unrelated' = it is about something else. Then say whether the explanation claims nothing beyond what the quotes "
    "state (explanation_supported true/false) and, if false, name the unsupported claim in 'issue' (one short sentence). "
    "Return JSON: {\"items\": [ {\"id\": <number>, \"quotes\": [ {\"n\": <quote number>, \"role\": \"cause\"|\"context\"|\"unrelated\"} ], \"explanation_supported\": true|false, \"issue\": <string or empty>} ]}.")


def judge_all(recs, llm_fn):
    """Second opinion on every report-grounded answer. Only ever makes an answer more cautious. Returns a short note if the judge was unavailable."""
    items = [(i, r) for i, r in enumerate(recs, 1) if r.get("status") in ("verified", "partial", "indirect") and r.get("explanation") and r.get("supporting_quotes")]
    if not (CFG.get("rag_judge", True) and llm_fn and items): return None
    lines = []
    for i, r in items:
        fg=r.get("figures"); comp=""
        if fg: comp=f"\nFigures computed from the financial statements (NOT claims about the quotes; never flag them): prior {_money(fg['prior'])}, current {_money(fg['current'])}, change {_money(fg['delta'])}"
        if r.get("bridge") or r.get("components"):
            comp+="; component changes: "+"; ".join(f"{b['label']} {_money(b['delta'])}" for b in (r.get("bridge") or r.get("components") or []) if b.get("delta") is not None)
        lines.append(f"### Item {i}: {r['label']} {move_text(r)} (FY{r['prior_year']} -> FY{r['current_year']}){comp}\nExplanation: {r['explanation']}\nQuotes:")
        lines += [f"  [{n}] {q['quote']}" for n, q in enumerate(r["supporting_quotes"], 1)]
    try: data = _parse_json(llm_fn(JUDGE_SYSTEM, "\n".join(lines) + "\n\nReturn the JSON object now."))
    except Exception as e: return f"judge call failed ({str(e)[:120]}); answers kept as checked by code"
    got = {}
    for x in (data or {}).get("items") or []:
        try: got[int(x.get("id"))] = x
        except Exception: pass
    if not got: return "judge returned nothing usable; answers kept as checked by code"
    for i, r in items:
        x = got.get(i)
        if not x: continue
        roles = {}
        for q in x.get("quotes") or []:
            try: roles[int(q.get("n"))] = str(q.get("role") or "").lower()
            except Exception: pass
        quotes = r["supporting_quotes"]; role_of = [roles.get(n, "") for n in range(1, len(quotes) + 1)]
        supported = x.get("explanation_supported") is not False; issue = str(x.get("issue") or "").strip()
        r["judge"] = dict(roles=role_of, explanation_supported=supported, issue=issue or None)
        if not any(role_of): continue                                  # no usable verdict on the quotes
        if all(ro == "unrelated" for ro in role_of if ro) and all(role_of):
            r.update(raw_unverified_explanation=r.get("explanation"), explanation=None, status="unverified", verification="automated review: the quotes are not about this movement", support_level="no")
            continue
        has_cause = any(ro == "cause" for ro in role_of)
        if has_cause:                                                  # keep the cause quotes first, drop the ones that are about something else
            keep = [q for q, ro in sorted(zip(quotes, role_of), key=lambda t: t[1] != "cause") if ro != "unrelated"]
            if keep and len(keep) != len(quotes):
                r["dropped_quotes"] = [q["quote"] for q, ro in zip(quotes, role_of) if ro == "unrelated"]
            if keep:
                r["supporting_quotes"] = keep; r["supporting_quote"] = keep[0]["quote"]; r["page"] = keep[0]["page"]; r["section"] = keep[0]["section"]
        elif r["status"] == "verified" or (r["status"] == "partial" and not r.get("via_components")):
            r["status"] = "indirect"; r["support_level"] = "indirect"
            r["unexplained_part"] = r.get("unexplained_part") or "Automated review: the quotes describe the metric but do not state why it changed."
        if not supported and r["status"] == "verified":
            r["status"] = "partial"; r["unexplained_part"] = r.get("unexplained_part") or f"Automated review: part of the explanation is not supported by the quotes ({issue or 'unspecified'})."
    return None


# ---------------- suggestions ----------------
SUGGEST_SYSTEM = (
    "You help financial auditors form hypotheses. The annual report's text does NOT explain the movements listed below. Using ONLY the figures in the table (and the movements already explained by the report, "
    "listed for context), suggest up to {n} possible explanations per movement. Rules: (1) each hypothesis is a mechanism that the figures themselves make plausible (for example receivables growing faster than "
    "revenue may point to slower collection; a fall in cost of sales with flat revenue may point to a margin change); (2) word it with 'may', 'could' or 'might', never as fact; (3) never name an event, company, "
    "product, person, place or amount that is not in the table, and never say the report states anything; (4) list the figures it rests on in 'uses', copying each field key, year and value exactly from the table; "
    "(5) 'check' is one concrete audit step (which note, ledger, schedule or confirmation would settle it); (6) confidence is 'low' or 'medium' (never 'high': nothing here is verified); "
    "(7) if the figures give no basis, return an empty list and explain briefly in 'note'. "
    "Return JSON: {{\"items\": [ {{\"id\": <number>, \"hypotheses\": [ {{\"text\": <string>, \"uses\": [ {{\"field\": <key>, \"year\": <year>, \"value\": <number>}} ], \"confidence\": <string>, \"check\": <string>}} ], \"note\": <string or empty>}} ]}}.")
_SAFE_CAPS = {"ifrs", "gaap", "altman", "january", "february", "march", "april", "june", "july", "august", "september", "october", "november", "december", "december"}
_NOT_FROM_REPORT = re.compile(r"\b(?:the|this|annual)\s+(?:annual\s+)?report\s+(?:states|says|notes|explains|attributes|mentions|discloses|indicates)\b|\baccording to the report\b", re.I)
_NUM_TOKEN = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s?(%|bn|billion|mn|million|m|k|thousand)?(?![\w])", re.I)


def _allowed_numbers(fin, ratios, moves):
    amounts, pcts = set(), set()
    for f, d in fin.items():
        vals = [v for v in d.values() if isinstance(v, (int, float))]
        amounts.update(abs(v) for v in vals)
        ys = sorted(d, reverse=True)
        for a, b in zip(ys, ys[1:]):
            if isinstance(d[a], (int, float)) and isinstance(d[b], (int, float)):
                amounts.add(abs(d[a] - d[b]))
                if d[b]: pcts.add(abs((d[a] - d[b]) / d[b]) * 100)
    for y, r in (ratios or {}).items():
        for v in (r or {}).values():
            if isinstance(v, (int, float)) and not isinstance(v, bool): pcts.add(abs(v)); pcts.add(abs(v) * 100); amounts.add(abs(v))
    for m in moves: pcts.add(abs(m["change_pct"]) * 100)
    return amounts, pcts


def _numbers_ok(text, amounts, pcts, extra_years=()):
    mult = dict(bn=1e9, billion=1e9, mn=1e6, million=1e6, m=1e6, k=1e3, thousand=1e3)
    for tok, unit in _NUM_TOKEN.findall(text or ""):
        try: v = float(tok.replace(",", ""))
        except ValueError: continue
        unit = (unit or "").lower()
        if unit == "%":
            if not any(abs(v - p) <= 0.6 for p in pcts): return False
        elif unit:
            x = v * mult[unit]
            if not any(abs(x - a) <= 0.02 * max(a, 1) for a in amounts): return False
        elif 1900 <= v <= 2100 and float(v).is_integer(): continue
        elif v <= 12 and float(v).is_integer(): continue
        elif v >= 1000:
            if not any(abs(v - a) <= 0.02 * max(a, 1) or abs(v * s - a) <= 0.02 * max(a, 1) for a in amounts for s in (1, 1e3, 1e6, 1e9)): return False
        elif not (any(abs(v - p) <= 0.6 for p in pcts) or any(abs(v - a) <= 0.02 * max(a, 1) for a in amounts)): return False
    return True


def _uses_ok(uses, fin):
    if not isinstance(uses, list) or not uses: return False
    for u in uses:
        try:
            d = fin.get(str(u.get("field"))) or {}; y = next((k for k in d if str(k) == str(u.get("year"))), None); v = float(u.get("value"))
        except Exception: return False
        if y is None or d[y] is None: return False
        t = d[y]
        if not any(abs(v * s - t) <= 0.01 * max(abs(t), 1) for s in (1, 1e3, 1e6, 1e9, 1e-3, 1e-6, 1e-9)): return False
    return True


def _numbers_digest(fin, ratios, prov=None):
    ys = sorted({y for d in fin.values() for y in d}, reverse=True)[:2]; lines = []
    for f in [k for k in FIELD_LABELS if k in fin]:
        vals = [(y, fin[f].get(y)) for y in ys]
        if any(v is None for _, v in vals): continue
        chg = f"{(vals[0][1] - vals[1][1]) / abs(vals[1][1]):+.1%}" if len(vals) == 2 and vals[1][1] else "n/a"
        est = " (ESTIMATE: derived from other lines, not printed in the statements)" if ((prov or {}).get(f) or {}).get("method") == "approx-ebit" else ""
        lines.append(f"{f} | {FIELD_LABELS[f]}{est} | " + " | ".join(f"{y}={v:,.0f}" for y, v in vals) + f" | change {chg}")
    rl = []
    for k in sorted({k for y in ys for k in (ratios.get(y) or {})}):
        vs = [(ratios.get(y) or {}).get(k) for y in ys]
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vs): rl.append(f"{k}: " + ", ".join(f"{y}={v:.3f}" for y, v in zip(ys, vs)))
    return "\n".join(lines), "\n".join(rl)


def suggest_all(recs, moves, fin, ratios, classification, llm_fn, prov=None):
    """Labelled, numbers-based hypotheses for every movement the report did not explain. Everything is validated by code (figures must exist in the extraction,
    no invented names, no claim that the report says it). Returns a note if the call failed, else None. Never changes status or the grounded fields."""
    targets = [(i, r) for i, r in enumerate(recs, 1) if r.get("status") in ("unverified", "insufficient_evidence")]
    if not (CFG.get("rag_suggestions", True) and llm_fn and targets and fin): return None
    table, rlines = _numbers_digest(fin, ratios or {}, prov)
    if not table: return None
    cl = classification or {}; prof = ", ".join(x for x in (f"sector {cl['sector']}" if cl.get("sector") else "", f"revenue tier {cl['tier']}" if cl.get("tier") else "") if x)
    known = [f"- {r['label']} {move_text(r)}: {r['explanation']}" for r in recs if r.get("status") in GROUNDED and r.get("explanation")]
    parts = [f"Company profile: {prof or 'unknown'}.", "Figures (field key | label | values | change):\n" + table]
    if rlines: parts.append("Ratios:\n" + rlines)
    if known: parts.append("Movements the report already explains (context only):\n" + "\n".join(known))
    mv = {m["field"]: m for m in moves}; asks = []
    for i, r in targets:
        m = mv.get(r["metric"])
        if not m: continue
        line = f"{i}. {_movement_context(m)}"
        if r.get("status") == "unverified" and r.get("raw_unverified_explanation"): line += f"  (An earlier attempt, rejected by the checks, said: \"{r['raw_unverified_explanation'][:200]}\". Treat as unreliable.)"
        asks.append(line)
    if not asks: return None
    parts.append("Movements to suggest explanations for:\n" + "\n".join(asks) + "\n\nReturn the JSON object now.")
    digest_words = {w.lower() for w in re.findall(r"[A-Za-z]+", "\n".join(parts) + " " + str((classification or {}).get("company_name") or ""))}
    try: data = _parse_json(llm_fn(SUGGEST_SYSTEM.format(n=CFG.get("suggest_max", 3)), "\n\n".join(parts)))
    except Exception as e: return f"suggestion call failed ({str(e)[:120]})"
    got = {}
    for x in (data or {}).get("items") or []:
        try: got[int(x.get("id"))] = x
        except Exception: pass
    amounts, pcts = _allowed_numbers(fin, ratios, moves); rank = dict(medium=0, low=1)
    for i, r in targets:
        x = got.get(i)
        if not x: continue
        good, dropped = [], 0
        for h in (x.get("hypotheses") or []):
            if not isinstance(h, dict): dropped += 1; continue
            text, check = str(h.get("text") or "").strip(), str(h.get("check") or "").strip()
            caps = [w for w in re.findall(r"(?<![.!?]\s)(?<!^)\b([A-Z][a-z]{2,})\b", text + " " + check) if w.lower() not in digest_words and w.lower() not in _SAFE_CAPS]
            if (not text or len(text) > 450 or len(check) > 300 or _NOT_FROM_REPORT.search(text + " " + check) or caps or not _uses_ok(h.get("uses"), fin)
                    or not _numbers_ok(text + " " + check, amounts, pcts)):
                dropped += 1; continue
            conf = str(h.get("confidence") or "low").lower(); conf = "medium" if conf in ("high", "medium") else "low"      # unverified hypotheses are never shown as high confidence
            good.append(dict(text=text, confidence=conf, check=check or None, uses=h["uses"]))
        good.sort(key=lambda h: rank[h["confidence"]]); good = good[:CFG.get("suggest_max", 3)]
        note = str(x.get("note") or "").strip() or (None if good else "No numbers-based suggestion could be validated for this movement.")
        r["suggestion"] = dict(kind="llm-suggestion", disclaimer=DISCLAIMER_LLM, hypotheses=good, rejected_by_checks=dropped, note=note or None,
                               model_attempt=(r.get("raw_unverified_explanation") if r.get("status") == "unverified" else None),
                               attempt_rejected_because=(r.get("verification") if r.get("status") == "unverified" else None))
    return None


def rag_summary(recs):
    """Counts for the report. Only report-grounded answers count as explained; suggestions never do."""
    c = Counter(r.get("status") for r in recs)
    return dict(movements=len(recs), explained_by_report=c.get("verified", 0) + c.get("partial", 0), of_which_verified=c.get("verified", 0), of_which_partial=c.get("partial", 0),
                indirect=c.get("indirect", 0), not_explained=c.get("unverified", 0) + c.get("insufficient_evidence", 0),
                llm_suggestions=sum(1 for r in recs if (r.get("suggestion") or {}).get("hypotheses")), other=c.get("llm_error", 0) + c.get("no_llm", 0))


# ---------------- gold-set scoring ----------------
def gold_template(result, path=None):
    """A JSON skeleton to fill in by hand from the PDF: for each movement, what the report really says caused it and a few words that would appear in a correct answer."""
    g = {r["metric"]: dict(label=r["label"], movement=move_text(r), truth="", keywords=[]) for r in result.get("interpretations", [])}
    if path:
        with open(path, "w") as fh: json.dump(g, fh, indent=2)
    return g


def score_gold(result, gold, show=True):
    """Compares the run with hand-marked truth. Keywords are matched case-insensitively in the explanation and quotes (report-grounded answers) or in the suggestions' text.
    A crude but honest measure: wrong_grounded = the report-backed answer shows none of the truth keywords; hypothesis_hit = a suggestion contains one."""
    rows = []
    for r in result.get("interpretations", []):
        t = gold.get(r["metric"])
        if not t or not t.get("keywords"): continue
        kws = [k.lower() for k in t["keywords"]]; grounded_text = " ".join([r.get("explanation") or ""] + [q["quote"] for q in r.get("supporting_quotes", [])]).lower()
        sug = r.get("suggestion") or {}; sug_text = " ".join(h["text"] + " " + (h.get("check") or "") for h in sug.get("hypotheses", [])).lower()
        if r.get("status") in GROUNDED: outcome = "grounded_correct" if any(k in grounded_text for k in kws) else "grounded_wrong"
        elif r.get("status") == "indirect": outcome = "indirect_correct" if any(k in grounded_text for k in kws) else "indirect_wrong"
        else: outcome = "withheld"
        hyp = None if outcome != "withheld" and not sug_text else (any(k in sug_text for k in kws) if sug_text else False)
        rows.append(dict(metric=r["metric"], status=r["status"], outcome=outcome, hypothesis_hit=hyp, truth=t.get("truth")))
    df = pd.DataFrame(rows); n = len(df)
    if not n: print("no gold entries with keywords matched this run"); return df
    c = df["outcome"].value_counts(); w = df[df["outcome"] == "withheld"]
    s = dict(n=n, correct=int(c.get("grounded_correct", 0)), wrong=int(c.get("grounded_wrong", 0)), indirect=int(c.get("indirect_correct", 0) + c.get("indirect_wrong", 0)), withheld=len(w),
             hypothesis_hits=int(w["hypothesis_hit"].fillna(False).sum()))
    if show:
        print(df.to_string(index=False)); print(f"\nGold movements: {n} | explained correctly by the report: {s['correct']} ({s['correct']/n:.0%}) | explained WRONGLY: {s['wrong']} ({s['wrong']/n:.0%}) | "
              f"indirect: {s['indirect']} | withheld: {s['withheld']} ({s['withheld']/n:.0%}) -> a suggestion contained the true cause in {s['hypothesis_hits']} of those")
    df.attrs["summary"] = s
    return df




import plotly.graph_objects as go
from plotly.subplots import make_subplots

INK, INK2, GRID, SURFACE = "#0b0b0b", "#52514e", "#e1e0d9", "#fcfcfb"
BLUE, ORANGE, AQUA = "#2a78d6", "#eb6834", "#1baf7a"
ZONE_FILL = {"Safe": "#c8e8c8", "Grey": "#fde7b0", "Distress": "#f3c9c9"}


def _unit(values, currency=None):
    """Display divisor and suffix. INR is shown in crore / lakh (what Indian readers expect); everything else in K / M / B / T."""
    m = max((abs(v) for v in values if v is not None), default=0)
    if currency == "INR":
        return (1e7, " Cr") if m >= 1e7 else (1e5, " L") if m >= 1e5 else (1, "")
    return (1e12, "T") if m >= 1e12 else (1e9, "B") if m >= 1e9 else (1e6, "M") if m >= 1e6 else (1e3, "K") if m >= 1e3 else (1, "")


def _unit_name(scale, currency=None):
    names = {1e3: "thousands", 1e5: "lakhs", 1e6: "millions", 1e7: "crores", 1e9: "billions"}
    if not scale or scale == 1: return f"{currency or '?'}, whole units"
    return f"{currency or '?'}, in {names.get(float(scale), 'x' + format(int(scale), ','))} (x{int(scale):,})"


def _wrap(text, width=60, max_chars=260):
    text = (text or "")
    text = text if len(text) <= max_chars else text[:max_chars - 1] + "…"
    return "<br>".join(textwrap.wrap(text, width))


def _fmt(v, kind):
    if v is None:
        return "n/a"
    return f"{v:.1%}" if kind == "pct" else f"{v:,.2f}"


STATUS_TEXT = {"insufficient_evidence": "Not explained in the retrieved text of the report.",
               "partial": "Partially explained; see verified evidence and unexplained portion.",
               "indirect": "Only indirect evidence was found; not treated as a clean verification.",
               "unverified": "The model's explanation could not be fully grounded in the report text, so it is withheld; see forte_output.json.",
               "llm_error": "The language model returned an error; see forte_output.json.",
               "no_llm": "No language model configured: retrieval only."}


def build_dashboard(fin, ratios, interpretations, meta):
    years = sorted({y for f in fin.values() for y in f})
    if not years:
        raise ValueError("Nothing was extracted - no dashboard to draw.")
    cur, prev = years[-1], (years[-2] if len(years) > 1 else None)
    g = lambda f, y: fin.get(f, {}).get(y)
    div, suf = _unit([v for f in ("revenue", "net_income", "total_assets", "total_liabilities", "total_equity")
                      for v in fin.get(f, {}).values()], meta.get("currency"))
    sym = {"USD": "$", "INR": "₹", "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "¥"}.get(meta.get("currency"), "")
    ys = [str(y) for y in years]

    specs = [[{"type": "indicator"}] * 4,
             [{"type": "xy", "colspan": 2}, None, {"type": "xy", "colspan": 2}, None],
             [{"type": "table", "colspan": 2}, None, {"type": "table", "colspan": 2}, None],
             [{"type": "table", "colspan": 4}, None, None, None]]
    fig = make_subplots(rows=4, cols=4, specs=specs, row_heights=[0.15, 0.27, 0.19, 0.39], vertical_spacing=0.07,
                        subplot_titles=("", "", "", "", "Revenue and net income", "Balance sheet",
                                        "Ratios (computed, no AI)", "Data quality",
                                        "Suggested explanations (for human review)"))

    for i, (f, title) in enumerate([("revenue", "Revenue"), ("net_income", "Net income"),
                                    ("total_assets", "Total assets")], start=1):
        v = g(f, cur)
        idiv, isuf = _unit([v, g(f, prev) if prev else None], meta.get("currency"))     # each tile in its own unit: $857.2M, not $0.9B
        ind = dict(mode="number+delta" if (prev and g(f, prev)) else "number",
                   value=None if v is None else v / idiv, title={"text": f"{title} · FY{cur}"},
                   number={"prefix": sym, "suffix": isuf, "valueformat": ",.1f"})
        if prev and g(f, prev):
            _ref = g(f, prev) / idiv          # a percentage change against a negative base points the wrong way, so show the plain difference then
            ind["delta"] = dict(reference=_ref, relative=_ref > 0, valueformat=".1%" if _ref > 0 else ",.1f", **({} if _ref > 0 else dict(prefix=sym, suffix=isuf)))
        fig.add_trace(go.Indicator(**ind), row=1, col=i)

    z = ratios.get(cur, {}).get("altman_z2")
    zone = ratios.get(cur, {}).get("altman_zone")
    _approx = ratios.get(cur, {}).get("altman_approx")
    _sub = "distress &lt;1.1 · grey 1.1-2.6 · safe &gt;2.6" + ("<br>approximate: a stand-in was used (see notes)" if _approx else "")
    if z is None:
        fig.add_trace(go.Indicator(mode="gauge", value=None, title={"text": "Altman Z″ · withheld" if (meta.get("gated") or ratios.get(cur, {}).get("withheld")) else "Altman Z″ · n/a"},
                                   gauge=dict(axis=dict(range=[-1, 8]), bar=dict(color=GRID))), row=1, col=4)
    elif -1 <= z <= 8:
        fig.add_trace(go.Indicator(
            mode="gauge+number", value=z,
            title={"text": f"Altman Z″ · {zone or 'n/a'}<br><span style='font-size:11px'>{_sub}</span>"},
            number={"valueformat": ".2f"},
            gauge=dict(axis=dict(range=[-1, 8]), bar=dict(color=BLUE, thickness=0.25),
                       steps=[dict(range=[-1, 1.1], color=ZONE_FILL["Distress"]),
                              dict(range=[1.1, 2.6], color=ZONE_FILL["Grey"]),
                              dict(range=[2.6, 8], color=ZONE_FILL["Safe"])])), row=1, col=4)
    else:                       # off the dial: pin the needle to the end and print the real number, instead of a clipped value
        fig.add_trace(go.Indicator(
            mode="gauge", value=min(max(z, -1), 8),
            title={"text": f"Altman Z″ = {z:,.2f}<br><span style='font-size:11px'>{zone or 'n/a'} · off the dial<br>{_sub}</span>"},
            gauge=dict(axis=dict(range=[-1, 8]), bar=dict(color=BLUE, thickness=0.25),
                       steps=[dict(range=[-1, 1.1], color=ZONE_FILL["Distress"]),
                              dict(range=[1.1, 2.6], color=ZONE_FILL["Grey"]),
                              dict(range=[2.6, 8], color=ZONE_FILL["Safe"])])), row=1, col=4)

    fig.add_trace(go.Bar(name="Revenue", x=ys, y=[None if g("revenue", y) is None else g("revenue", y) / div for y in years],
                         marker=dict(color=BLUE, cornerradius=4)), row=2, col=1)
    fig.add_trace(go.Bar(name="Net income", x=ys, y=[None if g("net_income", y) is None else g("net_income", y) / div for y in years],
                         marker=dict(color=ORANGE, cornerradius=4)), row=2, col=1)
    bal_years = [y for y in years if any(g(f, y) is not None for f in ("total_assets", "total_liabilities", "total_equity"))]
    for name, f, color in (("Total assets", "total_assets", BLUE), ("Total liabilities", "total_liabilities", ORANGE),
                           ("Total equity", "total_equity", AQUA)):
        fig.add_trace(go.Bar(name=name, x=[str(y) for y in bal_years], y=[None if g(f, y) is None else g(f, y) / div for y in bal_years],
                             marker=dict(color=color, cornerradius=4)), row=2, col=3)
    fig.update_yaxes(title_text=f"{sym}{suf}" if (sym or suf) else None, gridcolor=GRID, zerolinecolor=GRID)
    fig.update_xaxes(type="category", linecolor=GRID)

    rows = [("Current ratio", "current_ratio", "x"), ("Liabilities / equity", "liabilities_to_equity", "x"),
            ("Gross margin", "gross_margin", "pct"), ("Net margin", "net_margin", "pct"),
            ("Return on assets", "roa", "pct"), ("Altman Z″", "altman_z2", "x")]
    th = dict(fill_color="#f9f9f7", align="left", font=dict(color=INK, size=12), line_color=GRID)
    fig.add_trace(go.Table(
        header=dict(values=["Ratio"] + [f"FY{y}" for y in years], **th),
        cells=dict(values=[[r[0] for r in rows]] + [[_fmt(ratios.get(y, {}).get(r[1]), r[2]) for r in rows] for y in years],
                   align="left", fill_color=SURFACE, font=dict(color=INK2, size=12), line_color=GRID, height=26)),
        row=3, col=1)

    chk = meta.get("checks") or {}
    sp = meta.get("statement_pages") or {}
    dq = [("Validation checks", f"{chk.get('passed', '?')} passed, {chk.get('failed', '?')} failed"),
          ("Balance sheet", f"PDF p.{', '.join(map(str, sp.get('balance', []))) or 'not found'}"),
          ("Income statement", f"PDF p.{', '.join(map(str, sp.get('income', []))) or 'not found'}"),
          ("Units", _unit_name(meta.get("scale"), meta.get("currency")) if meta.get("scale") else str(meta.get("currency") or "?") + " (unit not stated)"),
          ("Accounts", (meta.get("basis") or "not stated").capitalize()),
          ("Text layer", f"OCR on {meta['ocr_pages']} pages - check figures" if meta.get("ocr_pages") else "Digital text"),
          ("Status", "RESULT WITHHELD - " + meta["gated"][:90] if meta.get("gated") else "Review needed" if meta.get("needs_review") else "All checks passed")]
    fig.add_trace(go.Table(
        header=dict(values=["Item", "Result"], **th),
        cells=dict(values=[[d[0] for d in dq], [d[1] for d in dq]], align="left", fill_color=SURFACE,
                   font=dict(color=INK2, size=12), line_color=GRID, height=26)), row=3, col=3)

    if interpretations:
        cells = [[f"{i['label']} ({move_text(i, 0)})" for i in interpretations],
                 [_wrap(i["explanation"], 80, 560) + ("<br><b>Unexplained:</b> " + _wrap(i.get("unexplained_part"), 70, 260) if i.get("unexplained_part") else "") if i["status"] in ("verified", "partial", "indirect") else STATUS_TEXT.get(i["status"], i["status"])
                  for i in interpretations],
                 ["<br><br>".join(_wrap(f"“{q['quote']}”", 72, 700) + f"<br>(p.{q['page']}, {q['section']}) [{q['verification']}]" for q in i.get("supporting_quotes", [])) if i["status"] in ("verified", "partial", "indirect") else "-"
                  for i in interpretations]]
    else:
        cells = [["-"], ["Explanations were skipped because the extracted numbers failed a check: " + _wrap(meta["gated"], 80, 200) if meta.get("gated")
                         else "No movement of 5-10% or more between the latest two years."], ["-"]]
    fig.add_trace(go.Table(
        columnwidth=[1.2, 3, 3],
        header=dict(values=["Metric", "Suggested explanation", "Evidence in report"], **th),
        cells=dict(values=cells, align="left", fill_color=SURFACE, font=dict(color=INK2, size=11),
                   line_color=GRID, height=28)), row=4, col=1)

    if zone in ("Grey", "Distress"):
        fig.add_annotation(
            text=("Z″ is a screening score, not a verdict. Accumulated deficits, negative equity, heavy debt, negative "
                  "working capital (common in consumer and retail businesses) and deferred revenue all pull it down; read it alongside cash, debt and the cash-flow statement."),
            xref="paper", yref="paper", x=0.0, y=0.352, xanchor="left", yanchor="top", showarrow=False,
            font=dict(size=11, color=INK2))
    flag = "  ·  AUTO-EXTRACTED: some checks failed, verify highlighted fields" if meta.get("needs_review") else ""
    if meta.get("basis") in ("consolidated", "standalone"): flag = f"  ·  {meta['basis'].capitalize()}" + flag
    if meta.get("gated"): flag += "  ·  RESULT WITHHELD"
    if meta.get("ocr_pages"):
        flag += f"  ·  OCR used on {meta['ocr_pages']} pages"
    fig.update_layout(width=1200, height=min(max(1100 + 160 * len(interpretations), 1400), 2400), paper_bgcolor=SURFACE, plot_bgcolor=SURFACE,
                      font=dict(family="system-ui, -apple-system, Segoe UI, sans-serif", color=INK2),
                      title=dict(text=f"FORTE · {meta.get('company') or meta.get('source', '')}" + (f"  ·  {meta['sector']}" if meta.get("sector") else "") + (f"  ·  {meta['tier']} revenue tier" if meta.get("tier") else "") + flag, x=0.01, font=dict(color=INK, size=16)),
                      barmode="group", bargap=0.35, legend=dict(orientation="h", y=0.565, x=0.0, yanchor="top"),
                      margin=dict(l=50, r=30, t=90, b=40))
    return fig


# ---------- orchestration ----------
def diagnose(pdf_path, force_pages=None, top=4):
    """Explain why Branch 1 found (or did not find) the statements: text layer, candidate pages, rows each method read."""
    doc = pymupdf.open(pdf_path)
    texts = [p.get_text() for p in doc]
    n = len(texts)
    empty = sum(1 for t in texts if len(t.strip()) < CFG["min_text_chars_per_page"])
    garbled = sum(1 for t in texts if "(cid:" in t or (len(t) > 200 and sum(ch.isalpha() for ch in t) / len(t) < 0.35))
    print(f"{os.path.basename(pdf_path)}: {n} pages | pages with no text: {empty} | pages that look garbled / number-only: {garbled}")
    cands = {}
    for kind in ("balance", "income"):
        rows = []
        for i, t in enumerate(texts):
            nn = sum(1 for tok in t.split() if parse_number(tok) is not None)
            rows.append((score_page(t, kind), nn, i))
        rows.sort(key=lambda r: (-r[0], r[2]))
        cands[kind] = rows[:top]
        print(f"\n{kind} statement - best candidate pages (need score >= 5 and >= {CFG['min_numeric_tokens']} numbers):")
        for sc, nn, i in rows[:top]:
            head = re.sub(r"\s+", " ", texts[i][:90])
            print(f"   PDF page {i + 1}: score {sc}, numbers {nn} | {head!r}")
    found = force_pages or find_statement_pages(texts)
    print("\npages the finder picked (1-indexed):", {k: [p + 1 for p in v] for k, v in found.items()})
    with pdfplumber.open(pdf_path) as pl:
        for kind in ("balance", "income"):
            pno = (found.get(kind) or [cands[kind][0][2]])[0]
            print(f"\n--- {kind}: reading PDF page {pno + 1} ---")
            print("unit statement:", detect_scale(texts[pno]), "| years in header:", find_years((pl.pages[pno].extract_text() or "").splitlines()))
            for name, rows in all_strategy_rows(pdf_path, pl.pages[pno], pno):
                hit = sum(1 for r in rows if match_label(r.label, kind))
                print(f"   {name}: {len(rows)} rows with numbers, {hit} recognised line items")
                for r in rows[:4]:
                    print(f"        {r.label[:50]!r} {r.values[:4]}")
            sample = re.sub(r"\s+", " ", texts[pno][:260])
            print("   raw text sample:", repr(sample))


def _empty_figure(msg):
    fig = go.Figure()
    fig.add_annotation(text=msg, showarrow=False, font=dict(size=16, color=INK2), xref="paper", yref="paper", x=0.5, y=0.5)
    fig.update_layout(width=900, height=300, paper_bgcolor=SURFACE, plot_bgcolor=SURFACE,
                      xaxis=dict(visible=False), yaxis=dict(visible=False))
    return fig


def _quote_names_metric(quote, rec):
    """True when the quote itself contains the movement's own label words ('Operating profit ...'), so sharing it with a neighbouring movement is legitimate."""
    lab = re.sub(r"\(.*", "", str(rec.get("label", ""))).lower()
    words = [w for w in re.findall(r"[a-z]{3,}", lab) if w not in ("total", "and", "the", "other", "net")]
    q = quote.lower()
    return bool(words) and all(w in q for w in words)


def _dedupe_interpretations(interpretations):
    """Mark repeated verified evidence; only downgrade a movement if it has no unique supporting quotes of its own."""
    seen = {}; borrowed = {r.get("metric") for r in interpretations if r.get("via_components")}
    for rec in interpretations:
        dup = []
        unique_quotes = 0
        for q in rec.get("supporting_quotes", []):
            key = _norm_text(q.get("quote", ""))
            if key in seen and seen[key] != rec.get("metric"):
                # a total that borrows its components' evidence (via_components) does not take that evidence away from them, and a quote that names this very metric is its own support
                if rec.get("via_components") or seen[key] in borrowed or _quote_names_metric(q.get("quote", ""), rec):
                    unique_quotes += 1
                    continue
                dup.append(seen[key])
            elif key:
                seen[key] = rec.get("metric")
                unique_quotes += 1
        if dup and unique_quotes == 0:
            rec["same_evidence_as"] = sorted(set(dup))
            if rec.get("status") == "verified":
                rec["status"] = "indirect"
                rec["support_level"] = "indirect"
                rec["unexplained_part"] = "Same evidence is already used for " + ", ".join(sorted(set(dup))) + "; distinct support for this metric was not established."
    return interpretations


# ======================================================================
# Company profile for benchmarking: company name, sector, revenue tier
# ======================================================================
# The three tiers are defined on revenue in USD. The bands were read off forte_benchmark_dataset.xlsx, where every sector
# splits the same way: Low = $11.5M-$62M, Mid = $72M-$540M, High = $920M-$8.2B. Any cut inside the gaps reproduces all
# 30 rows; these are round numbers inside them. Change them in CFG (tier_low_max / tier_high_min) if the dataset changes.
BENCH_SECTORS = ("Tech/SaaS", "E-commerce", "Manufacturing", "Healthcare/Pharma", "Financial Services/Fintech",
                 "Consumer Goods & Food", "Retail", "Energy/Utilities", "Media & Telecom", "Transport & Logistics")
CFG.update(tier_low_max=70e6, tier_high_min=750e6)
# Approximate fixed rates (USD per 1 unit of currency). The bands are wide (10x gaps), so a few percent of FX drift
# only matters for companies within ~15% of a band edge, and those are flagged.
FX_TO_USD = dict(USD=1.0, EUR=1.08, GBP=1.27, JPY=0.0067, CNY=0.14, INR=0.012, AUD=0.66, CAD=0.73, CHF=1.12, HKD=0.128,
                 SGD=0.74, NZD=0.60, SEK=0.094, DKK=0.145, NOK=0.092, KRW=0.00073, BRL=0.19, MXN=0.055, ZAR=0.055,
                 THB=0.028, MYR=0.22, AED=0.272, ILS=0.27, TWD=0.031, PLN=0.25)

# industry -> (benchmark sector or None for "Other", [(regex, weight)])
_IND = {
 "Software & cloud": ("Tech/SaaS", [(r"software[- ]as[- ]a[- ]service|\bsaas\b", 4), (r"\bsoftware\b", 2), (r"\bcloud\b", 1.5),
     (r"annual recurring revenue|\barr\b", 3), (r"\bsubscription", 1), (r"cyber ?security", 2), (r"data analytics|analytics platform", 2),
     (r"semiconductor|integrated circuits?|\bmram\b|\bwafers?\b|fabless", 6), (r"information technology|\bit services\b", 1.5), (r"artificial intelligence|machine learning", 1),
     (r"\bdevelopers?\b", 1), (r"licen[sc]e revenue", 1), (r"data cent(?:er|re)s?", 1), (r"digital platform", 1.5)]),
 "Internet & e-commerce": ("E-commerce", [(r"e-?commerce", 4), (r"online marketplace", 4), (r"online retail", 3), (r"gross merchandise|\bgmv\b", 4),
     (r"fulfil?lment cent", 3), (r"online stores?", 2), (r"direct[- ]to[- ]consumer", 2), (r"\bsellers\b", 1), (r"last[- ]mile", 1.5),
     (r"marketplace", 1), (r"online shopping|shopping platform", 2)]),
 "Industrial & auto manufacturing": ("Manufacturing", [(r"manufactur", 1.5), (r"production facilit", 2), (r"\baircraft\b|\baerospace\b", 3),
     (r"machinery", 3), (r"\bindustrial\b", 1), (r"automotive|\bvehicles?\b", 2), (r"\bcomponents\b", 1), (r"\bassembly\b", 1.5),
     (r"\bsteel\b", 2), (r"machining|tooling", 2), (r"\bbacklog\b", 1.5), (r"\boems?\b|original equipment", 2), (r"capital goods", 3),
     (r"printers?|cameras?|\bimaging\b|optical", 2), (r"electronics", 1.5), (r"\bfactor(?:y|ies)\b", 1.5),
     (r"\btractors?\b|farm equipment|two[- ]wheelers?|passenger vehicles?|utility vehicles?|commercial vehicles?|\bsuvs?\b", 3)]),
 "Healthcare & pharma": ("Healthcare/Pharma", [(r"pharmaceutical", 3), (r"biotech|biopharm", 3), (r"clinical trials?", 3), (r"\bfda\b|\bema\b", 2),
     (r"\bdrugs?\b", 1.5), (r"therapeutic|therapies|therapy", 2), (r"\bpatients?\b", 2), (r"\bhospitals?\b", 3), (r"medical devices?", 3),
     (r"diagnostic", 2), (r"formulations|active pharmaceutical ingredients|\bandas?\b", 3), (r"health ?care", 2), (r"rehabilitation", 2), (r"oncology", 2), (r"rare disease", 3), (r"medicare|medicaid", 2),
     (r"\bphysicians?\b", 1.5), (r"gamma knife|radiation therapy|proton", 3), (r"\bclinical\b", 1)]),
 "Banking, insurance & fintech": ("Financial Services/Fintech", [(r"\bbanking\b|bank holding|\bretail bank|private bank", 2.5), (r"\bbanks?\b", .15),
     (r"insurance contracts?|insurance revenue|insurance business|insurance (?:company|group|subsidiar)|\binsurers?\b|life insurance|general insurance", 3),
     (r"\binsurance\b", .15), (r"(?:gross|net|written|earned) premiums?|premiums? (?:income|earned|written)|insurance premiums?", 4), (r"\bpremiums?\b", .1),
     (r"net interest income|net interest margin", 4), (r"loan portfolio|loans and advances|loan book|loan origination|loans to customers", 3), (r"\bloans?\b", .1),
     (r"\blending\b|\blenders?\b", 1.5), (r"asset management|wealth management|fund management", 3), (r"assets under management|\baum\b", 4),
     (r"payment (?:processing|services|solutions|platform|provider)|payments (?:company|business|fintech)", 3), (r"\bpayments?\b", .1), (r"fintech", 4),
     (r"capital adequacy|\bbasel\b|\bcet1\b|tier 1 capital", 4), (r"\bmortgages?\b", 1), (r"net asset value per share|listed investment|investment company", 3),
     (r"brokerage|stockbrok|broker-dealer", 2), (r"underwriting (?:profit|result|income)|\bunderwriters?\b", 2), (r"reinsurance", 2.5), (r"superannuation", 2),
     (r"customer deposits|deposits from customers|demand deposits", 3), (r"financial services (?:company|group|business|provider)", 2), (r"non-performing assets?|\bnpas?\b|\bcasa\b|priority sector lending", 4), (r"insurance carriers?|carrier partners|insurance (?:agents?|agency|brokers?|brokerage|marketplace)|licensed agents?", 3)]),
 "Energy": ("Energy/Utilities", [(r"oil (?:and|&) gas", 4), (r"exploration and production", 3), (r"petroleum", 3), (r"\bdrilling\b", 2), (r"\bbarrels?\b|\bboe\b", 3),
     (r"refiner", 3), (r"renewable energy|solar|wind farm", 2), (r"\bcrude\b", 2), (r"\blng\b", 2), (r"\bwells?\b", 1), (r"\bgas fields?\b", 3)]),
 "Utilities": ("Energy/Utilities", [(r"electric utility|regulated utilit", 4), (r"transmission and distribution", 3), (r"public utilit", 4), (r"water utilit", 3),
     (r"kilowatt|\bmwh\b|\bgwh\b", 2), (r"rate case", 4), (r"electricity generation", 3)]),
 "Real estate": (None, [(r"real estate investment trust|\breit\b", 4), (r"rental income", 2), (r"\btenants?\b", 2), (r"\boccupancy\b", 1.5),
     (r"square (?:feet|metres|meters)", 2), (r"property portfolio", 3), (r"investment propert", 2)]),
 "Media & telecom": ("Media & Telecom", [(r"wireless|broadband|telecommunications?", 3), (r"\bspectrum\b", 3), (r"broadcast|streaming|television|cable networks", 3),
     (r"\bfilm\b|\bstudios?\b|box office", 3), (r"advertising revenue", 2), (r"publishing", 2), (r"\bsubscribers\b", 1.5), (r"content", .5)]),
 "Sports clubs & live entertainment": (None, [(r"football club|rugby club|cricket club|sports? (?:club|franchise)|\bthe club\b", 3), (r"matchday|match day", 4), (r"\bleague\b", 0.5), (r"premier league|champions league|\buefa\b", 2),
     (r"player (?:registrations?|trading|wages|amortisation|amortization)|transfer (?:fees?|window)|\bsquad\b|first team", 3), (r"season tickets?|\bstadium\b", 3),
     (r"sponsorship|broadcasting rights|commercial revenue", 1.5), (r"concerts?|live events?|\bventues?\b|\bticket sales\b", 2)]),
 "Consumer goods & food": ("Consumer Goods & Food", [(r"\bbeer\b|brewer|beverages?", 3), (r"tobacco|cigarettes?", 4), (r"packaged food|food products", 3), (r"\bbrands?\b", 1),
     (r"consumer (?:products|goods)", 3), (r"cosmetics|apparel|footwear", 3), (r"\bsnacks?\b|\bdairy\b", 2),
     (r"\bfmcg\b|fast[- ]moving consumer", 4), (r"personal care|home care|beauty (?:and|&) wellbeing|foods? (?:and|&) refreshment|skin care|hair care", 3), (r"\bsoaps?\b|detergents?|\btea\b", 1.5)]),
 "Retail": ("Retail", [(r"same[- ]store sales|comparable store sales|comparable sales", 4), (r"supermarkets?|grocery", 3), (r"department stores?", 3),
     (r"\bretailers?\b", 2), (r"\bstores\b", 1.5), (r"\bmerchandise\b", 2)]),
 "Hospitality, gaming & leisure": (None, [(r"\bhotels?\b", 3), (r"revpar|rooms available|occupancy rate", 4), (r"\bresorts?\b", 3), (r"casino|gaming|sportsbook|igaming|wagering|\bbetting\b", 4),
     (r"\bguests\b", 2), (r"tourism", 2)]),
 "Transport & logistics": ("Transport & Logistics", [(r"\bfreight\b|\blogistics\b|\bshipping\b", 2.5), (r"\bairlines?\b|\bpassengers\b", 2.5), (r"railway|railroad", 3),
     (r"\bfleet\b", 1.5), (r"\bvessels?\b", 2), (r"trucking", 3)]),
 "Mining & materials": (None, [(r"\bmining\b|\bmines?\b|\bore\b", 3), (r"\bgold\b|\bcopper\b|\blithium\b|iron ore|\bcoal\b", 2), (r"chemicals", 3),
     (r"\bcement\b|aggregates", 3), (r"mineral (?:resources|licen)", 2)]),
 "Shell / investment vehicle": (None, [(r"shell company|reverse takeover|reverse acquisition|blank cheque|\bspac\b", 4), (r"acquisition opportunit", 3), (r"prospective target|target (?:company|business)|evaluating acquisition", 3), (r"non-binding term sheet", 2)]),
 "Construction & engineering": (None, [(r"construction contracts?|infrastructure projects?|civil engineering", 3), (r"\bcontractors?\b", 1.5)]),
}
_IND_RX = {k: (sec, [(re.compile(rx, re.I), w) for rx, w in terms]) for k, (sec, terms) in _IND.items()}
_CORP_SUFFIX = r"(?:inc\.?|incorporated|corp\.?|corporation|limited|ltd\.?|plc|group|holdings?|company|co\.|n\.v\.|s\.a\.|ag|se|a/s|ab|asa|bank)"


_NAME_BAD = re.compile(r"(?i)table of|contents|annual report|financial statements|sustainability|integrated report|form 10-k|form 20-f|securities and exchange|"
                       r"^(the|parent|general|company|co|our|this|these|net|total|for|with|as|in|at|to|and|by|of|a|an)\b|\bthe (company|group|corporation)\b|page \d|\d{4}|^[^A-Za-z]")
_SUF = r"(?:Inc\.?|Incorporated|Corp\.?|Corporation|Limited|Ltd\.?|plc|PLC|Group|Holdings?|Company|N\.V\.|AG|SE|A/S|AB|ASA|S\.A\.|Bank|Health|Therapeutics|Technologies|Services)"
_TOK = r"(?:[A-Z][\w.'\u2019-]*|&)"
_ENT = r"(" + _TOK + r"(?:\s+(?:" + _TOK + r"|of|and)){0,5}?\s+" + _SUF + r")(?![\w])"


_NAME_STOP = set("annual report contents content highlights message letter strategy sustainability financial group chair chairman ceo cfo board directors year results "
                 "overview business table page statements statement consolidated notes company limited corporate governance risk review summary "
                 "january february march april may june july august september october november december fiscal our the we in with of and for to a an "
                 "united states america new about key performance remuneration audit auditor independent introduction who what why how".split())
_LEAD = re.compile(r"(?i)^(?:directors.? report|report of the directors|corporate directory|corporate governance|chair(?:man)?.s (?:letter|report|statement)|"
                   r"strategic report|report|annual)\s+")


def _tidy_name(n):
    n = re.sub(r"\s+", " ", n).strip(" _-|:,;")
    n = _LEAD.sub("", n)
    n = re.sub(r"[\u2019']s$", "", n)
    return n.title().replace("Plc", "plc").replace("&Amp;", "&") if n.isupper() else n


_HDR_SUF = r"(?:limited|ltd\.?|inc\.?|incorporated|plc|corp\.?|corporation|n\.v\.|ag|se|a/s|holdings?|group|company|co\.)"
_HDR_PREFIX = re.compile(r"(?i)^(?:to the (?:members|shareholders|stockholders|board of directors|directors)(?: of)?|for and on behalf of|for|of|the members of|financial statements of)\s+")
_HDR_BAD = re.compile(r"(?i)annual report|financial statements|table of|contents|sustainability|^(?:the )?(?:company|group)\b|\bauditors?\b|chartered|\bllp\b|private limited|\bthe group\b")


def _running_header_name(doc):
    """The company's name as it is printed on its own page headers/footers and in the auditor's addressee line ('THE ENSIGN GROUP, INC.' on 35 pages,
    'To the members of 1Spatial plc', 'For Mahindra & Mahindra Limited'). A line that is only a name counts; the most repeated one wins (3+ times)."""
    cnt, forms = Counter(), {}
    for pg in doc:
        try: lines = [l.strip() for l in pg.get_text().splitlines() if l.strip()]
        except Exception: continue
        for l in lines[:8] + lines[-4:]:
            if len(l) > 70: continue
            s = _HDR_PREFIX.sub("", l).strip(" ,;:")
            if _HDR_BAD.search(s) or len(s.split()) > 7: continue
            if not re.fullmatch(r"(?i)(?:the\s+)?[A-Za-z0-9][A-Za-z0-9&.,'\u2019 -]{2,55}?\s+" + _HDR_SUF + r"\.?", s): continue
            key = re.sub(r"[^a-z0-9]", "", re.sub(r"(?i)^the\s+", "", s).lower().replace("&", "and"))
            cnt[key] += 1
            if key not in forms or (forms[key].isupper() and not s.isupper()): forms[key] = s
    if not cnt: return None
    key, n = cnt.most_common(1)[0]
    return _tidy_name(forms[key]) if n >= 3 else None


def company_name(pdf_path, fallback=None):
    """Best guess of the company's name. A 10-K/20-F cover ('... (Exact name of registrant ...)') decides outright; otherwise
    candidates are collected from the report's own definition '(the "Company")', the running 'X Annual Report' header and
    recurring 'Xxx Yyy Inc./Limited/Group' mentions in the first pages, and the best-supported one wins. Falls back to the PDF
    title, then the file name. Returns (name, how)."""
    stem = fallback or os.path.splitext(os.path.basename(pdf_path))[0]
    try:
        doc = pymupdf.open(pdf_path)
        pages = [doc[i].get_text() for i in range(min(80, len(doc)))]
        title = (doc.metadata or {}).get("title") or ""
    except Exception:
        return stem, "file name"
    head = re.sub(r"[ \t]+", " ", "\n".join(pages[:3]))
    m = re.search(r"\n\s*([^\n]{3,80}?)\s*\n\s*\(?\s*exact name of (?:the )?registrant", head, re.I)
    if m and not _NAME_BAD.search(m.group(1)):
        return _tidy_name(m.group(1)), "cover page (exact name of registrant)"
    try: hn = _running_header_name(doc)
    except Exception: hn = None
    if hn: return hn, "page headers / auditor's addressee line"
    flat = re.sub(r"\s+", " ", " ".join(pages)); cand = Counter()
    for x in re.findall(r"(" + _TOK + r"(?:\s+(?:" + _TOK + r"|of|and))*?,?(?:\s+" + _SUF + r")?)\s*\((?:the\s+)?[\"\u201c\u2018']?(?:Company|Group|Corporation|Registrant)[\"\u201d\u2019']?\)", flat):
        if not _NAME_BAD.search(x) and 2 <= len(x.split()) <= 7: cand[_tidy_name(x.rstrip(","))] += 4
    for pg in pages[:15]:
        for x in re.findall(r"(" + _TOK + r"(?:\s+(?:" + _TOK + r"|of|and)){0,5}?)\s*(?:[-\u2013\u2014|]\s*)?(?:ANNUAL|Annual) (?:REPORT|Report)", pg):
            if not _NAME_BAD.search(x) and len(x.split()) <= 6: cand[_tidy_name(x)] += 3
    for x in re.findall(_ENT, flat):
        if not _NAME_BAD.search(x): cand[_tidy_name(x)] += 1
    low = flat.lower()
    cover = re.sub(r"\s+", " ", " ".join(pages[:2]))                      # brand words on the cover that run through the whole report ('Sobi', 'Canon', 'FOX')
    for x in set(re.findall(r"\b((?:[A-Z][A-Za-z&'\u2019-]{1,}|[A-Z]{2,})(?:\s+(?:[A-Z][A-Za-z&'\u2019-]+|&|of|and)){0,3})\b", cover)):
        words = x.lower().split()
        if all(w in _NAME_STOP for w in words) or words[0] in _NAME_STOP or _NAME_BAD.search(x): continue
        n = low.count(x.lower()); caps = len(re.findall(r"\b" + re.escape(x) + r"\b", flat))
        if n >= (15 if len(words) == 1 else 4) and caps >= 0.8 * n: cand[_tidy_name(x)] += 3     # a brand is (almost) always capitalised; 'Global' is not
    scored = sorted(((sc + min(low.count(c.lower()), 60) ** 0.5, c) for c, sc in cand.items() if low.count(c.lower()) >= 3), reverse=True)
    if scored:
        return scored[0][1], "recurs in the report"
    if title.strip() and len(title) < 80 and not re.search(r"(?i)\.pdf$|untitled|microsoft", title):
        return title.strip(), "pdf title"
    return stem, "file name"


def classify_sector(chunks, min_score=12.0):
    """Score every industry lexicon on the report's business description (Item 1 / directors' report / overview / the first
    pages) and, at a lower weight, on the whole report. Returns the benchmark sector (or 'Other'), the industry, a confidence
    and the terms that decided it, so the call can be audited."""
    biz = " ".join(c.text for c in chunks if c.section_type in ("business", "mdna") or c.page_start <= 30).lower()
    allt = " ".join(c.text for c in chunks).lower()
    scores, ev = {}, {}
    for ind, (sec, terms) in _IND_RX.items():
        tot, hits = 0.0, []
        for rx, w in terms:
            nb, na = len(rx.findall(biz)), len(rx.findall(allt))
            s = w * min(nb, 8) + 0.25 * w * min(max(na - nb, 0), 20)
            if s:
                tot += s; hits.append((rx.pattern.split("|")[0].replace("\\b", "").replace("\\", "")[:28], na, s))
        scores[ind] = tot; ev[ind] = sorted(hits, key=lambda h: -h[2])[:5]
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    (top, ts), (second, ss) = ranked[0], ranked[1]
    if ts < min_score:
        return dict(sector="Unclassified", industry=None, confidence=0.0, runner_up=None, evidence=[], scores={})
    sec = _IND[top][0] or "Other"
    conf = round(ts / (ts + ss), 2) if ts + ss else 0.0
    return dict(sector=sec, industry=top, confidence=conf, runner_up=second if ss >= 0.5 * ts else None,
                evidence=[dict(term=t, mentions=n) for t, n, _ in ev[top]], scores={k: round(v, 1) for k, v in ranked[:4]})


def revenue_tier(revenue, currency):
    """High / Mid / Low on revenue converted to USD. Returns dict(tier, revenue_usd, basis, near_boundary). The FX rate used is always shown."""
    if revenue is None or revenue <= 0:
        return dict(tier=None, revenue_usd=None, basis="revenue was not extracted or is not positive", near_boundary=False)
    rate, note = FX_TO_USD.get(currency or "", None), ""
    if rate is None:
        rate, note = 1.0, f" (currency {currency or 'unknown'} not in the FX table: treated as USD)"
    usd = revenue * rate
    lo, hi = CFG["tier_low_max"], CFG["tier_high_min"]
    tier = "Low" if usd < lo else "High" if usd >= hi else "Mid"
    near = any(abs(usd - edge) <= 0.15 * edge for edge in (lo, hi))
    shown = f"{usd/1e9:,.2f}B" if usd >= 1e9 else f"{usd/1e6:,.1f}M"
    return dict(tier=tier, revenue_usd=usd, near_boundary=near,
                basis=f"revenue ${shown} USD{'' if currency == 'USD' else f' (from {currency or chr(63)} at about {rate:g} USD per unit)'}{note}; "
                      f"Low < ${lo/1e6:,.0f}M <= Mid < ${hi/1e6:,.0f}M <= High")


def profile_company(pdf_path, chunks, fin, currency, ratios=None, unreliable=None, sector_override=None, tier_override=None, basis=None):
    """Everything the benchmark sheet needs as one record (same columns as forte_benchmark_dataset.xlsx).
    unreliable: a reason string when the extracted numbers failed a hard check - the tier is then 'Unknown', never guessed from bad revenue.
    sector_override / tier_override: the user's confirmed answer, used instead of the automatic call."""
    name, how = company_name(pdf_path)
    sec = classify_sector(chunks)
    notes = []
    if sector_override:
        sec = dict(sector=sector_override, industry=None, confidence=1.0, runner_up=None, evidence=[], scores={}); notes.append(f"sector set by the user: {sector_override}")
    rev = fin.get("revenue", {}); years = sorted(rev)
    cur = rev[years[-1]] if years else None
    prev = rev[years[-2]] if len(years) > 1 else None
    if unreliable:
        tier = dict(tier=None, revenue_usd=None, near_boundary=False, basis=f"not assigned - the extracted numbers failed a check ({unreliable})")
        notes.append("tier not assigned because the extracted numbers failed a hard check; fix the extraction first")
    else:
        tier = revenue_tier(cur, currency)
    if tier_override and tier_override in ("Low", "Mid", "High"):
        tier = dict(tier, tier=tier_override, basis=f"set by the user: {tier_override}"); notes.append(f"tier set by the user: {tier_override}")
    growth = (cur / prev - 1) * 100 if cur is not None and prev not in (None, 0) and prev > 0 and cur > 0 else None
    gp = fin.get("gross_profit", {}).get(years[-1]) if years else None
    op = fin.get("operating_income", {}).get(years[-1]) if years else None
    margin, mbasis = ((gp / cur * 100, "gross margin") if gp is not None and cur else
                      (op / cur * 100, "operating margin") if op is not None and cur else (None, None))
    needs_confirm = False
    if sec["sector"] in ("Other", "Unclassified"):
        notes.append("no benchmark peer group for this industry in the dataset" if sec["sector"] == "Other" else "sector could not be determined")
    elif not sector_override:
        ru_sector = _IND[sec["runner_up"]][0] if sec.get("runner_up") in _IND else None
        if (sec["confidence"] < 0.6 or sec["runner_up"]) and ru_sector != sec["sector"]:
            needs_confirm = True
            notes.append(f"sector call is not clear-cut (runner-up: {sec['runner_up'] or 'none'}, confidence {sec['confidence']}) - confirm it with "
                         f"benchmark(result, dataset, sector='...') or run_forte(..., sector='...')")
    if tier["near_boundary"]:
        notes.append("revenue is within 15% of a tier boundary, so approximate FX or rounding could change the tier")
    ta = fin.get("total_assets", {}).get(years[-1]) if years else None
    rate = FX_TO_USD.get(currency or "", 1.0)
    if tier["tier"] == "Low" and ta and ta * rate > 1e9 and not tier_override:
        notes.append(f"total assets (about ${ta * rate / 1e9:,.1f}B) are far larger than a Low-tier revenue suggests - check the revenue line and the unit, or this is a lender/holding company")
    if basis == "standalone":
        notes.append("figures are the company's standalone accounts, not the consolidated group")
    out = dict(company_name=name, company_name_source=how, sector=sec["sector"], industry=sec["industry"],
               sector_confidence=sec["confidence"], sector_runner_up=sec["runner_up"], sector_evidence=sec["evidence"], needs_sector_confirmation=needs_confirm,
               tier=tier["tier"], tier_basis=tier["basis"], revenue_usd=tier["revenue_usd"], fiscal_year=years[-1] if years else None,
               notes=notes)
    out["benchmark_row"] = {"Sector": sec["sector"] if sec["sector"] in BENCH_SECTORS else None, "Tier": tier["tier"],
                            "Company Name": name, "Annual Revenue (USD)": round(tier["revenue_usd"]) if tier["revenue_usd"] is not None else None,
                            "YoY Revenue Growth (%)": round(growth, 1) if growth is not None and not unreliable else None,
                            "Market Share Change (%)": None,       # not in an annual report
                            "Gross/Profit Margin (%)": round(margin, 1) if margin is not None and not unreliable else None,
                            "_margin_basis": mbasis, "_industry_if_other": sec["industry"] if sec["sector"] not in BENCH_SECTORS else None}
    return out


def _load_peers(dataset_path):
    """Peer table with every metric computed here from the raw statement columns (never from cached spreadsheet formulas).
    v2 workbook = a 'Peers' sheet of raw figures; the original 30-row workbook is still read (returns schema='legacy')."""
    try: xl = pd.ExcelFile(dataset_path)
    except Exception: return None, "legacy"
    if "Peers" not in xl.sheet_names:
        return pd.read_excel(dataset_path), "legacy"
    df = xl.parse("Peers"); fx = dict(FX_TO_USD)
    try:
        a = xl.parse("Assumptions", header=None)
        for _, r in a.iterrows():
            if isinstance(r[0], str) and re.fullmatch(r"[A-Z]{3}", r[0].strip()) and isinstance(r[1], (int, float)): fx[r[0].strip()] = float(r[1])
    except Exception: pass
    num = lambda c: pd.to_numeric(df[c], errors="coerce")
    rev, prior, gp, op, ni, ta, tca, tcl, tl, te, re_ = (num(c) for c in ("Revenue", "Revenue, prior year", "Gross profit", "Operating income", "Net income", "Total assets",
                                                                       "Total current assets", "Total current liabilities", "Total liabilities", "Total equity (incl. NCI)", "Retained earnings"))
    df["revenue_usd"] = rev * df["Currency"].map(lambda c: fx.get(str(c).strip(), np.nan)) * 1e6
    df["Tier"] = df["revenue_usd"].map(lambda v: "Low" if v < CFG["tier_low_max"] else "High" if v >= CFG["tier_high_min"] else "Mid")
    df["growth"] = np.where(prior > 0, rev / prior - 1, np.nan)
    df["gross_margin"] = np.where(rev > 0, gp / rev, np.nan); df["operating_margin"] = np.where(rev > 0, op / rev, np.nan); df["net_margin"] = np.where(rev > 0, ni / rev, np.nan)
    df["roa"] = np.where(ta > 0, ni / ta, np.nan); df["current_ratio"] = np.where(tcl > 0, tca / tcl, np.nan); df["liabilities_to_equity"] = np.where(te > 0, tl / te, np.nan)
    z = 6.56 * (tca - tcl) / ta + 3.26 * re_ / ta + 6.72 * op / ta + 1.05 * te / tl
    df["altman_z2"] = np.where((ta > 0) & (tl > 0), z, np.nan)
    return df, "v2"


# metric key -> (label, how to print it, name of the legacy-free comparison)
_BM_METRICS = (("growth", "Revenue growth", "pct"), ("gross_margin", "Gross margin", "pct"), ("operating_margin", "Operating margin", "pct"), ("net_margin", "Net margin", "pct"),
               ("roa", "Return on assets", "pct"), ("current_ratio", "Current ratio", "x"), ("liabilities_to_equity", "Liabilities / equity", "x"), ("altman_z2", "Altman Z''", "x"))


def _company_metrics(result):
    fin = result.get("financials") or {}; rat = result.get("ratios") or {}
    ys = sorted({y for d in fin.values() for y in d}); 
    if not ys: return {}
    y = ys[-1]; r = rat.get(y) or {}; g = lambda f, yy=y: (fin.get(f) or {}).get(yy)
    rev, prior, op = g("revenue"), g("revenue", ys[-2]) if len(ys) > 1 else None, g("operating_income")
    out = dict(growth=(rev / prior - 1) if rev and prior and prior > 0 else None, gross_margin=r.get("gross_margin"), operating_margin=(op / rev) if op is not None and rev else None,
               net_margin=r.get("net_margin"), roa=r.get("roa"), current_ratio=r.get("current_ratio"),
               liabilities_to_equity=r.get("liabilities_to_equity") if (r.get("liabilities_to_equity") or 0) > 0 else None, altman_z2=r.get("altman_z2"))
    return {k: v for k, v in out.items() if v is not None}


def _bm_name(s): return re.sub(r"[^a-z0-9]", "", str(s).lower().replace("incorporated", "inc").replace("corporation", "corp"))


def benchmark(result, dataset_path, show=True, core_only=False, sector=None):
    """Place a company among its real-company peers: same sector and revenue tier when there are at least 3, else the whole sector.
    Each ratio is compared with the SAME ratio of the peers (gross margin with gross margin, never with a different margin), shows the
    peer median, the range, where the company ranks, how many peers stand behind the comparison and how reliable that is.
    sector: confirm or change the automatic sector call (one of BENCH_SECTORS). Required when the call was a tie (needs_sector_confirmation)."""
    cl = result["classification"]; row = dict(cl.get("benchmark_row") or {})
    df, schema = _load_peers(dataset_path)
    if sector:
        if sector not in BENCH_SECTORS:
            msg = f"Unknown sector '{sector}'. Choose one of: {', '.join(BENCH_SECTORS)}."
            if show: print(msg)
            return dict(peers=0, message=msg)
        row["Sector"] = sector
    elif cl.get("needs_sector_confirmation"):
        msg = (f"Sector needs confirming before benchmarking: the report scores as '{cl.get('sector')}' but also close to '{cl.get('sector_runner_up')}'. "
               f"Call benchmark(result, dataset, sector='{cl.get('sector')}') (or the other one) to go ahead. Nothing was compared.")
        if show: print(msg)
        return dict(peers=0, message=msg, needs_sector_confirmation=True)
    if row.get("Sector") is None or df is None:
        why = ("no comparable peer group: this report looks like '" + str(cl.get("industry")) + "', an industry the peer workbook does not cover") if cl.get("sector") == "Other" and cl.get("industry") else ("; ".join(cl.get("notes") or []) or "sector or tier missing")
        msg = "No benchmark peers: " + why + ". The company's own ratios are still shown above; nothing is compared with unrelated companies."
        if show: print(msg)
        return dict(peers=0, message=msg)
    if schema == "legacy": return _benchmark_legacy(result, df, row, show)
    me = _bm_name(row.get("Company Name") or cl.get("company_name"))
    pool = df[(df["Sector"] == row["Sector"]) & (df["Company"].map(_bm_name) != me)]
    if core_only and "Peer fit" in pool: pool = pool[pool["Peer fit"] == "Core"]
    if row.get("Tier") is None:      # no revenue tier (e.g. a pre-revenue company): compare with the whole chosen sector instead of giving up
        same_tier = pool.iloc[0:0]; group, basis = pool, f"all {row['Sector']} peers (this company's revenue tier is unknown)"
    else:
        same_tier = pool[pool["Tier"] == row["Tier"]]
        group, basis = (same_tier, f"{row['Sector']} peers in the {row['Tier']} revenue tier") if len(same_tier) >= 3 else (pool, f"all {row['Sector']} peers (only {len(same_tier)} in the {row['Tier']} tier)")
    out = dict(sector=row["Sector"], tier=row["Tier"], peers=len(group), peer_names=group["Company"].tolist(), sector_peers=len(pool), basis=basis, metrics={}, schema="v2",
               adjacent_peers=group.loc[group["Peer fit"] == "Adjacent", "Company"].tolist() if "Peer fit" in group else [], warnings=[])
    if len(group) < 5: out["warnings"].append(f"only {len(group)} peers stand behind this comparison - treat it as a rough guide")
    cur_code = (result.get("meta") or {}).get("currency")
    if cur_code and "Currency" in df and cur_code not in set(df["Currency"].astype(str).str.strip()):
        out["warnings"].append(f"no peer in the workbook reports in {cur_code}: margins and growth are comparable in principle, but the peers are listed in other markets (and any size comparison uses approximate FX), so this is indicative, not like-for-like")
    mine = _company_metrics(result)
    _lat = sorted((result.get("ratios") or {}))[-1:] 
    if _lat and (result["ratios"][_lat[0]] or {}).get("altman_approx"):
        out["warnings"].append("the company's Altman Z'' is approximate (" + str(result["ratios"][_lat[0]]["altman_approx"]) + ") while the peers' is not")
    for key, label, kind in _BM_METRICS:
        v = mine.get(key)
        if v is None: continue
        g = group[key].dropna(); sec = pool[key].dropna(); t = same_tier[key].dropna()
        if g.empty: continue
        lo, hi, med = float(g.min()), float(g.max()), float(g.median())
        pos = "above the peer range" if v > hi else "below the peer range" if v < lo else "within the peer range"
        rank = int((g > v).sum()) + 1
        rel = "reasonable" if len(g) >= 8 else "indicative" if len(g) >= 3 else "too few peers to rely on"
        out["metrics"][label] = dict(company=v, peer_median=med, peer_min=lo, peer_max=hi, n=int(len(g)), position=pos, rank=f"{rank} of {len(g) + 1}",
                                     tier_median=float(t.median()) if len(t) else None, tier_n=int(len(t)), sector_median=float(sec.median()) if len(sec) else None, sector_n=int(len(sec)),
                                     reliability=rel, kind=kind)
    if show:
        print(f"{row.get('Company Name')}: compared with {basis} ({out['peers']} peers: {', '.join(out['peer_names'])})")
        for w in out["warnings"]: print("  warning:", w)
        if out["adjacent_peers"]: print(f"  note: loose business matches in this group: {', '.join(out['adjacent_peers'])} (benchmark(..., core_only=True) leaves them out)")
        fmt = lambda v, k: (f"{v:.1%}" if k == "pct" else f"{v:.2f}")
        for label, d in out["metrics"].items():
            print(f"  {label}: company {fmt(d['company'], d['kind'])} vs peer median {fmt(d['peer_median'], d['kind'])} (range {fmt(d['peer_min'], d['kind'])} to {fmt(d['peer_max'], d['kind'])}, n={d['n']}) "
                  f"-> {d['position']}, ranks {d['rank']} from the highest  [{d['reliability']}]")
        if not out["metrics"]: print("  no comparable ratio could be computed for this company.")
    return out


def _benchmark_legacy(result, df, row, show):
    peers = df[(df["Sector"] == row["Sector"]) & (df["Tier"] == row["Tier"])]
    out = dict(sector=row["Sector"], tier=row["Tier"], peers=len(peers), peer_names=peers["Company Name"].tolist(), metrics={}, schema="legacy")
    for col in ("YoY Revenue Growth (%)", "Gross/Profit Margin (%)"):
        v = row.get(col)
        if v is None or peers.empty: continue
        med = float(peers[col].median()); lo, hi = float(peers[col].min()), float(peers[col].max())
        pos = "above the peer range" if v > hi else "below the peer range" if v < lo else "within the peer range"
        out["metrics"][col] = dict(company=v, peer_median=round(med, 1), peer_min=lo, peer_max=hi, position=pos)
    if show:
        print(f"{row['Company Name']}: {row['Sector']} / {row['Tier']} tier  ({out['peers']} peers: {', '.join(out['peer_names'])})")
        for col, d in out["metrics"].items():
            print(f"  {col}: company {d['company']:.1f} vs peer median {d['peer_median']:.1f} (range {d['peer_min']:.1f} to {d['peer_max']:.1f}) -> {d['position']}")
    return out



def _gate(ex, ratios):
    """Hard failures (balance identity, non-positive revenue, a misread-column jump, statements from different sets of accounts) mean the inputs cannot be right.
    The Z'' of the affected years is withheld, and when one of the two latest years is affected the explanations, suggestions and tier are skipped too."""
    years = sorted({y for f in ex["fin"].values() for y in f})
    bad = {y for y in (ex.get("bad_years") or [])}; allbad = bool(ex.get("all_years_bad"))
    reasons = [("all years" if v["year"] == "all" else f"FY{v['year']}") + f": {v['check']} - {v['detail']}" for v in ex.get("hard_failures", [])]
    blocked = set(years) if allbad else bad & set(years)
    for y in blocked:
        r = ratios.get(y)
        if r: r["altman_z2"] = None; r["altman_zone"] = None; r["withheld"] = True
    gated = None
    if reasons and (allbad or (bad & set(years[-2:]))):
        gated = reasons[0] + (f" (+{len(reasons) - 1} more)" if len(reasons) > 1 else "")
    return dict(blocked_years=sorted(blocked), gated=gated, reasons=reasons)


def run_forte(pdf_path, llm_fn=None, embedder=None, out_dir=".", force_pages=None, show_summary=True, sector=None, tier=None, progress=None):
    """sector / tier: optional confirmed answers (a name from BENCH_SECTORS; 'Low'/'Mid'/'High') used instead of the automatic call."""
    _t0 = time.time()
    say = (lambda msg, *a, **k: print(f"[{time.time() - _t0:5.0f}s] {msg}", *a, **k)) if show_summary else (lambda *a, **k: None)
    _prog = progress or (lambda _stage: None)
    _prog("finding_pages")
    say("1/4 checking the text layer (OCR runs only if it is unreadable; ~1 s/page)...")
    readable, ocr_pages = ensure_readable(pdf_path, out_dir)         # OCR only if the text layer is unreadable / scanned
    _prog("reading_tables")
    say("2/4 reading the financial statements...")
    ex = validate(fill_gaps(derive_fields(extract_financials(readable, force_pages)), llm_fn))
    if not ocr_pages and not (ex["pages"].get("balance") or ex["pages"].get("income")):
        # nothing found: a few garbled pages may be hiding the statements, so OCR even a handful of them
        readable, ocr_pages = ensure_readable(pdf_path, out_dir, min_garbled=1)
        if ocr_pages:
            ex = validate(fill_gaps(derive_fields(extract_financials(readable, force_pages)), llm_fn))
    if ocr_pages:
        ex["warnings"].insert(0, f"{len(ocr_pages)} page(s) had an unreadable text layer and were read with OCR - "
                                 "check the figures against the PDF.")
    _prog("validating_scoring")
    ratios = compute_ratios(ex["fin"])
    gate = _gate(ex, ratios)
    _prov = ex["prov"]
    _approx = [t for t, ok in (("EBIT estimated as pre-tax income + interest", (_prov.get("operating_income") or {}).get("method") == "approx-ebit"),
                               ("'Other equity' used for retained earnings", (_prov.get("retained_earnings") or {}).get("method") == "proxy-other-equity")) if ok]
    if _approx:
        for r in ratios.values():
            if r.get("altman_z2") is not None: r["altman_approx"] = "; ".join(_approx)

    _prog("reading_commentary")
    say("3/4 chunking the report" + ("..." if gate["gated"] else " and embedding it (first run downloads the embedding model)..."))
    chunks = build_chunks(readable, ocr_pages=ocr_pages)
    if gate["gated"]:
        say("explanations skipped: " + gate["gated"])
        rag, moves, interpretations = None, [], []
        rag_context = dict(gated=gate["gated"])
    else:
        if embedder is None:
            try:
                embedder = Embedder()
            except Exception as e:
                ex["warnings"].append(f"Dense embeddings unavailable ({e}); using keyword retrieval (BM25).")
                embedder = None
        rag = RagIndex(chunks, embedder)
        if rag.embed_error:
            ex["warnings"].append(f"Dense embeddings unavailable ({rag.embed_error}); using keyword retrieval (BM25).")
        _sp = [p + 1 for v in ex["pages"].values() for p in v]
        if _sp: rag.set_narrative(min(_sp))
        moves = detect_movements(ex["fin"], prov=ex["prov"])
        interpretations, rag_context = explain_all(moves, rag, llm_fn, say, fin=ex["fin"], prov=ex["prov"])
        _dedupe_interpretations(interpretations)

    _bs = ex.get("bases") or {}
    basis = _bs.get("balance") if _bs.get("balance") and _bs.get("balance") == _bs.get("income") else ("mixed" if _bs.get("balance") and _bs.get("income") else (_bs.get("balance") or _bs.get("income")))
    try:
        classification = profile_company(readable if os.path.exists(readable) else pdf_path, chunks, ex["fin"], ex["currency"], ratios,
                                         unreliable=gate["gated"], sector_override=sector, tier_override=tier, basis=basis)
    except Exception as e:                       # the benchmark profile must never break the audit run
        classification = dict(company_name=None, sector="Unclassified", tier=None, notes=[f"profile failed: {e}"], benchmark_row={})
    rag_notes = [rag_context["review"]] if rag_context and rag_context.get("review") else []
    if llm_fn is not None and interpretations and not gate["gated"]:
        say("4/4 labelled suggestions for movements the report does not explain...")
        try: _sn = suggest_all(interpretations, moves, ex["fin"], ratios, classification, llm_fn, ex["prov"])
        except Exception as e: _sn = f"suggestions failed ({str(e)[:120]})"
        if _sn: rag_notes.append(_sn)
    meta = dict(source=os.path.basename(pdf_path), currency=ex["currency"], scale=ex["scale"], basis=basis, gated=gate["gated"], blocked_years=gate["blocked_years"],
                needs_review=ex["needs_review"], ocr_pages=len(ocr_pages),
                checks=dict(passed=sum(v["passed"] for v in ex["validation"]), failed=sum(not v["passed"] for v in ex["validation"])),
                statement_pages={k: [p + 1 for p in v] for k, v in ex["pages"].items()},
                n_chunks=len(chunks), company=classification.get("company_name"), sector=classification.get("sector"), tier=classification.get("tier"))
    say("done")
    out = dict(
        meta=meta,
        financials={f: {str(y): v for y, v in d.items()} for f, d in ex["fin"].items()},
        field_status={f: {str(y): s for y, s in d.items()} for f, d in ex["flags"].items()},
        provenance=ex["prov"],
        gaps=ex.get("gap_report", []),
        validation=ex["validation"],
        warnings=ex["warnings"],
        ratios={str(y): {k: (round(v, 4) if isinstance(v, float) else v) for k, v in r.items()} for y, r in ratios.items()},
        interpretations=interpretations,
        rag_context=rag_context,
        rag_summary=rag_summary(interpretations),
        rag_notes=rag_notes,
        classification=classification,
    )
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "forte_output.json"), "w") as fh:
        json.dump(out, fh, indent=2, default=str)
    if ex["fin"]:
        fig = build_dashboard(ex["fin"], ratios, interpretations, meta)
    else:                                  # nothing read: explain instead of crashing
        fig = _empty_figure("No financial statements could be read from this PDF - see the diagnosis printed above")
        print("Branch 1 read no numbers from this PDF. Diagnosis:\n")
        for w in ex["warnings"]:
            print("  note:", w)
        diagnose(pdf_path, force_pages)
    fig.write_html(os.path.join(out_dir, "forte_dashboard.html"), include_plotlyjs="cdn")

    if show_summary and ex["fin"]:
        df = pd.DataFrame(ex["fin"]).T.sort_index(axis=1, ascending=False)
        df = df.reindex([f for f in FIELD_LABELS if f in df.index])         # statement order, not discovery order
        df.index = [FIELD_LABELS.get(i, i) for i in df.index]
        print(f"Statement pages (1-indexed): {meta['statement_pages']} | scale: {ex['scale']} | currency: {ex['currency']} | accounts: {basis or 'not stated'}")
        c = classification
        print(f"Company: {c.get('company_name')} | Sector: {c.get('sector')}" + (f" ({c.get('industry')}, confidence {c.get('sector_confidence')})" if c.get('industry') else "")
              + f" | Tier: {c.get('tier') or 'Unknown'} - {c.get('tier_basis')}")
        for n in c.get("notes", []): print("  note:", n)
        if gate["gated"]:
            print("\n*** RESULT WITHHELD: the extracted numbers failed a hard check, so the Altman Z'' zone, the explanations and the tier are not shown.")
            for r_ in gate["reasons"]: print("    -", r_)
        print(df.to_string(float_format=lambda v: f"{v:,.0f}", na_rep="-"))
        failed = [v for v in ex["validation"] if not v["passed"]]
        print(f"\nValidation: {len(ex['validation']) - len(failed)} passed, {len(failed)} failed")
        for v in failed:
            when = "all years" if v["year"] == "all" else f"FY{v['year']}"
            print(f"  FAIL {when}: {v['check']} - {v['detail']}")
        for w in ex["warnings"]:
            print("  note:", w)
        _open = [g for g in out["gaps"] if g["how"] == "missing"]
        for g in out["gaps"]:
            if g["how"] == "not applicable": print(f"  n/a: {pretty_field(g['field'])} - {g['detail']}")
        for g in _open:
            print(f"  MISSING: {pretty_field(g['field'])} FY{g['year']} - {g['detail']}")
    out["figure"] = fig
    return out


def evaluate(extracted_financials, truth, rel_tol=0.005):
    """Field-level accuracy. truth = {'2024': {'revenue': 123.0, ...}, ...} in the same absolute units."""
    hit = tot = 0
    misses = []
    for y, fields in truth.items():
        for f, want in fields.items():
            tot += 1
            got = extracted_financials.get(f, {}).get(int(y), extracted_financials.get(f, {}).get(str(y)))
            if got is not None and abs(got - want) <= rel_tol * max(abs(want), 1):
                hit += 1
            else:
                misses.append((y, f, want, got))
    return dict(accuracy=hit / tot if tot else None, n=tot, misses=misses)


# ======================================================================
# Convenience helpers (used by the notebook and the CLI; the FastAPI backend can call run_forte directly)
# ======================================================================
def get_key(name):
    """A secret from Colab's Secrets panel, else from the environment."""
    try:
        from google.colab import userdata
        return userdata.get(name)
    except Exception:
        return os.environ.get(name)


def get_groq_key():
    return get_key("GROQ_API_KEY")


def make_llm(provider="groq"):
    """An llm_fn for 'groq' (secret GROQ_API_KEY) or 'gemini' (secret GEMINI_API_KEY); None if no key is found
    (extraction + retrieval still run)."""
    provider = provider.lower()
    name = {"groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY"}[provider]
    key = get_key(name)
    if not key:
        print(f"No {name} found: running extraction + retrieval only (no generated explanations).")
        return None
    print(f"LLM provider: {provider} ({CFG['gemini_model'] if provider == 'gemini' else CFG['groq_model']})")
    return gemini_llm(key) if provider == "gemini" else groq_llm(key)


def show_rag(result):
    """For each movement: status, all code-verified quotes with pages, failure reason, and retrieval trace."""
    if (result.get("rag_context") or {}).get("gated"):
        print("Explanations were skipped: " + result["rag_context"]["gated"] + ". Fix the extraction (force_pages=..., or enter the figures with fill_missing) and run again.")
        return
    if not result["interpretations"]:
        print(f"No movement was large enough to explain (line items: {CFG['driver_threshold']:.0%}, totals: {CFG['movement_threshold']:.0%}), so there is nothing for the RAG step to do.")
        try:
            big = detect_movements(result["financials"], threshold=0.0, top_n=5, prov=result.get("provenance"))
            if big: print("Largest changes between the latest two years: " + "; ".join(f"{m['label']} {move_text(m)}" for m in big))
        except Exception: pass
        print("To explain smaller moves, set e.g.  forte.CFG['movement_threshold'] = 0.05  before running the report.")
        return
    ctx = result.get("rag_context")
    if ctx:
        print(f"Context mode: the model read {ctx['passages']} passages ({ctx['chars']:,} chars, pages {ctx['pages'][0]}-{ctx['pages'][1]}); commentary used {ctx['commentary_used']}/{ctx['commentary_passages']} passages" + ("  [trimmed to the budget]" if ctx.get("trimmed") else "") + (f"\n   NOTE: {ctx['batch']}" if ctx.get("batch") else ""))
    sm = result.get("rag_summary")
    if sm: print(f"Summary: {sm['explained_by_report']}/{sm['movements']} movements explained by the report ({sm['of_which_verified']} verified, {sm['of_which_partial']} partial); indirect {sm['indirect']}; not explained {sm['not_explained']} (LLM suggestions given for {sm['llm_suggestions']}, these do NOT count as explained)")
    for n in result.get("rag_notes") or []: print("   NOTE:", n)
    for r in result["interpretations"]:
        print(f"\n=== {r['label']} {move_text(r)} (FY{r['prior_year']} -> FY{r['current_year']})  status={r['status']}" + ("  [retried]" if r.get("retried") else "") + ("  [via components]" if r.get("via_components") else ""))
        if r["status"] == "llm_error": print("   error:", r["verification"])
        if r.get("explanation"):
            print("  ", r["explanation"])
            for j,q in enumerate(r.get("supporting_quotes", []),1):
                role = (r.get("judge") or {}).get("roles") or []; tag = f" <{role[j-1]}>" if j-1 < len(role) and role[j-1] else ""
                print(f"   quote {j}: \"{q['quote']}\" (p.{q['page']}, {q['section']})  [{q['verification']}]{tag}")
            if r.get("unexplained_part"): print("   UNEXPLAINED/PARTIAL:", r["unexplained_part"])
            if r.get("loose_wording"): print("   wording not found in the quotes (check):", ", ".join(r["loose_wording"]))
            if r.get("same_evidence_as"): print("   same evidence as:", ", ".join(r["same_evidence_as"]))
            if (r.get("judge") or {}).get("issue"): print("   reviewer flagged:", r["judge"]["issue"])
        elif r["status"] == "unverified":
            print("   withheld:", r.get("verification")); print("   model said:", r.get("raw_unverified_explanation"))
        elif r["status"] == "insufficient_evidence":
            print("   the report passages the model was given do not explain this movement.")
            why = (r.get("llm_response") or {}).get("unexplained_part")
            if why: print("   model's own note:", why)
            if r.get("debug"): print("   (forte.show_failures(result) prints the raw model answers)")
        if r.get("bridge"):
            print("   numbers bridge: " + "; ".join(f"{b['label']} {_money(b['delta'])}" + (f" ({b['share']:.0%})" if b.get("share") is not None else "") for b in r["bridge"]))
        sg = r.get("suggestion")
        if sg:
            print("   --- LLM SUGGESTION (not from the report, not evidence) ---")
            print("   " + sg["disclaimer"])
            if sg.get("model_attempt"): print(f"   earlier model attempt (rejected: {sg.get('attempt_rejected_because')}): {sg['model_attempt']}")
            for k, h in enumerate(sg["hypotheses"], 1):
                print(f"   hypothesis {k} [{h['confidence']} confidence]: {h['text']}")
                if h.get("check"): print(f"      to check: {h['check']}")
                if h.get("uses"): print("      based on: " + "; ".join(f"{FIELD_LABELS.get(u.get('field'), u.get('field'))} {u.get('year')}" for u in h["uses"]))
            if not sg["hypotheses"] and sg.get("note"): print("   ", sg["note"])
        for h in r.get("retrieved") or []: print(f"   p.{h['page']:<3} score {h['score']:.2f} | {h['section'][:40]:40s} | {h.get('preview','')[:90]}")


# ---------------- batch scorecard (company-independent) ----------------
_SC_KEY = ["revenue", "net_income", "total_assets", "total_liabilities", "total_equity", "total_current_assets", "total_current_liabilities", "retained_earnings", "operating_income"]


def scorecard(pdfs, llm_fn=None, embedder=None, out_dir="scorecard_out", show=True):
    """Run FORTE over many reports and score each with checks that do not depend on which company it is: how many of the 9 key statement lines were read
    (the ones Altman Z'' needs plus revenue and net income), whether the statement checks (balance identity, subtotals) passed, whether Z'' came out, whether the
    report was flagged for review, and - with an LLM - how many movements were explained by the report, only indirectly, or withheld (rejected by a code check or
    judged insufficient). Returns a DataFrame; the last rows are the averages. A run that crashes is recorded, not hidden."""
    rows = []
    for pdf in pdfs:
        t0 = time.time(); name = os.path.basename(pdf)
        try:
            r = run_forte(pdf, llm_fn=llm_fn, embedder=embedder, out_dir=os.path.join(out_dir, os.path.splitext(name)[0]), show_summary=False)
        except Exception as e:
            rows.append(dict(report=name, error=str(e)[:120])); continue
        fin = r["financials"]; years = sorted({y for d in fin.values() for y in d})
        cur = years[-1] if years else None
        got = sum(1 for f in _SC_KEY if cur is not None and (fin.get(f) or {}).get(cur) is not None)
        z = (r["ratios"].get(cur) or {}).get("altman_z2") if cur else None
        sm = r["rag_summary"]; n_mv = sm["movements"]
        rows.append(dict(report=name, company=r["meta"].get("company"), sector=r["meta"].get("sector"), tier=r["meta"].get("tier"),
                         key_lines=got, checks_passed=r["meta"]["checks"]["passed"], checks_failed=r["meta"]["checks"]["failed"], z2=None if z is None else round(z, 2),
                         flagged_for_review=bool(r["meta"].get("needs_review")), movements=n_mv, explained=sm["explained_by_report"], indirect=sm["indirect"],
                         withheld=sm["not_explained"], seconds=round(time.time() - t0)))
    df = pd.DataFrame(rows)
    ok = df[df.get("error").isna()] if "error" in df else df
    if len(ok):
        agg = dict(report="AVERAGE / TOTAL", key_lines=round(ok.key_lines.mean(), 2), checks_failed=int(ok.checks_failed.sum()),
                   z2=f"{ok.z2.notna().mean():.0%} computed", flagged_for_review=f"{ok.flagged_for_review.mean():.0%} flagged",
                   movements=int(ok.movements.sum()), explained=int(ok.explained.sum()), indirect=int(ok.indirect.sum()), withheld=int(ok.withheld.sum()))
        df = pd.concat([df, pd.DataFrame([agg])], ignore_index=True)
    if show:
        pd.set_option("display.width", 220, "display.max_columns", 30)
        print(df.to_string(index=False))
        if len(ok):
            print(f"\nExtraction: {ok.key_lines.mean():.1f}/9 key lines read on average; statement checks all passed on {(ok.checks_failed == 0).mean():.0%} of reports; Z'' computed on {ok.z2.notna().mean():.0%}.")
            if llm_fn is not None and ok.movements.sum():
                print(f"RAG: {ok.explained.sum()}/{ok.movements.sum()} movements explained by the report ({ok.explained.sum() / ok.movements.sum():.0%}), {ok.indirect.sum()} indirect, "
                      f"{ok.withheld.sum()} withheld. A high 'withheld' share means the checks are strict or the commentary is thin: forte.show_failures(result) says which.")
    return df


def offline_self_test():
    """No network/API/model download: fake embeddings + fake LLM over real-world regression fixtures."""
    class FakeEmbedder:
        def _v(self, text):
            v=np.zeros(64,dtype="float32")
            for w in _rag_terms(text):
                h=int(hashlib.md5(w.encode()).hexdigest()[:8],16); v[h%64]+=1.0
            n=np.linalg.norm(v); return v/n if n else v
        def encode_docs(self,texts): return np.asarray([self._v(t) for t in texts],dtype="float32")
        def encode_query(self,q): return self._v(q)
    class FakeLLM:
        def __init__(self,responses): self.responses=list(responses); self.calls=0
        def __call__(self,system,user):
            self.calls+=1; x=self.responses[min(self.calls-1,len(self.responses)-1)]; return json.dumps(x)
    def m(field,label,prior,current,year=2023):
        loss=field in ("net_income","operating_income") and prior<0 and current<0
        pct=(abs(current)-abs(prior))/abs(prior) if loss else (current-prior)/abs(prior)
        return dict(field=field,label=label,tier=1,current_year=year,prior_year=year-1,current=current,prior=prior,
                    change_pct=pct,direction="increase" if pct>0 else "decrease",loss=loss,swing=None)
    texts=[
      ("Operating income was $328,035 for the year ended December 31, 2023 compared to $339,010 for the year ended December 31, 2022, a decline of $10,975 (3.2%).",40,"MD&A"),
      ("Other expenses were $79,583 and $118,448 for the years ended December 31, 2023 and 2022, respectively.",41,"MD&A"),
      ("Income tax expense was $64,926 for the year ended December 31, 2023 compared to income tax expense of $61,861 for the year ended December 31, 2022.",42,"Income Taxes"),
      ("Cash and cash equivalents increased by $19,732 and $55,525 in 2023 and 2022. Cash provided by operations was $209,984 and related primarily to the timing of receipt of receivables from customers. Cash used in financing activities was $175,652 and primarily consisted of dividends and distributions on common stock of $126,232.",43,"Liquidity and Capital Resources"),
      ("The operating loss in 2024 included impairment charges totaling $6.13 billion, primarily related to goodwill and intangible assets.",55,"Results of Operations"),
      ("For 2024, we reported a net loss from continuing operations attributable to Paramount of $6.20 billion compared with a net loss from continuing operations attributable to Paramount of $1.28 billion in 2023. The comparison was impacted by the charges noted above.",56,"Results of Operations"),
    ]
    chunks=[Chunk(i,t,sec,"mdna" if sec!="Income Taxes" else "notes",pg,pg) for i,(t,pg,sec) in enumerate(texts)]
    rag=RagIndex(chunks,FakeEmbedder())
    # 1) multi-quote: all three independent quotes must survive code verification.
    ni=m("net_income","Net income",158701,183526)
    llm=FakeLLM([{"evidence":"sufficient","explanation":"Operating income declined, other expenses changed, and income tax expense increased.","supporting_quotes":[{"quote":texts[0][0],"passage_id":1},{"quote":texts[1][0],"passage_id":2},{"quote":texts[2][0],"passage_id":3}],"support_level":"full","unexplained_part":""}])
    r=explain_movement(ni,rag,llm); assert len(r["supporting_quotes"])==3 and r["status"] in ("verified","partial"), r
    # 2) Vector cash: quoted increase differs from balance-sheet movement -> partial, never silently reconciled.
    cash=m("cash","Cash and cash equivalents",224580,268600)
    llm=FakeLLM([{"evidence":"sufficient","explanation":"Cash provided by operations related primarily to the timing of receipt of receivables from customers, while financing activities primarily consisted of dividends and distributions on common stock.","supporting_quotes":[{"quote":texts[3][0],"passage_id":1}],"support_level":"full","unexplained_part":""}])
    r=explain_movement(cash,rag,llm); assert r["status"]=="partial" and r["unexplained_part"], r
    # 3) Paramount: operating-loss-only evidence for net loss must trigger a retry/downgrade; better net-loss evidence is accepted.
    pm=m("net_income","Net loss",-576,-6149,2024)
    bad={"evidence":"sufficient","explanation":"The operating loss included impairment charges.","supporting_quotes":[{"quote":texts[4][0],"passage_id":1}],"support_level":"full","unexplained_part":""}
    good={"evidence":"sufficient","explanation":"The report states that the net loss comparison was impacted by the charges noted above.","supporting_quotes":[{"quote":texts[5][0],"passage_id":2}],"support_level":"full","unexplained_part":""}
    llm=FakeLLM([bad,good]); r=explain_movement(pm,rag,llm); assert llm.calls>=2 and r["support_level"]!="indirect" and r["status"] in ("verified","partial"), r
    # 4) made-up number is rejected even though quote itself is real.
    llm=FakeLLM([{"evidence":"sufficient","explanation":"Operating income declined by $999,999.","supporting_quotes":[{"quote":texts[0][0],"passage_id":1}],"support_level":"full","unexplained_part":""}]*3)
    r=explain_movement(ni,rag,llm); assert r["status"]=="unverified" and r.get("unsupported_numbers"), r
    # 5) made-up quote is rejected after retry/snap attempts.
    llm=FakeLLM([{"evidence":"sufficient","explanation":"Income tax expense increased.","supporting_quotes":[{"quote":"This sentence is entirely fabricated and does not occur in the annual report.","passage_id":1}],"support_level":"full","unexplained_part":""}]*3)
    r=explain_movement(ni,rag,llm); assert r["status"]=="unverified", r
    # 6) irrelevant passages + honest insufficient remains insufficient.
    irr=[Chunk(0,"The company discusses office leases and employee headcount without explaining net income.","Other","other",9,9)]
    rr=RagIndex(irr,FakeEmbedder()); llm=FakeLLM([{"evidence":"insufficient","explanation":"","supporting_quotes":[],"support_level":"no","unexplained_part":""}])
    r=explain_movement(ni,rr,llm); assert r["status"]=="insufficient_evidence", r
    print("offline_self_test: PASS (multi-quote, cash partial, metric support retry, number guard, quote guard, insufficiency)")
    return True


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="FORTE: extract statements + grounded explanations from an annual-report PDF")
    ap.add_argument("pdf")
    ap.add_argument("--out", default=".", help="folder for forte_output.json and forte_dashboard.html")
    a = ap.parse_args(argv)
    res = run_forte(a.pdf, llm_fn=make_llm(), out_dir=a.out)
    show_rag(res)


if __name__ == "__main__":
    main()
