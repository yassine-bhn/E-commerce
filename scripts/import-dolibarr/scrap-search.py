#!/usr/bin/env python3
"""Search-driven exact matcher for pending Dolibarr-imported products
still without a picture.

For each picturless product:
  1. Build a clean designation query from the dump label (drop supplier
     codes / order noise).
  2. Search MWB Trading (mwb.tn, French B2B catalogue with structured
     specs + variant tables) then Benzahra (benzahra.tn) when MWB has no
     acceptable candidate.
  3. Fetch the top candidate pages and VERIFY strictly:
       - core word coverage / containment / jaccard against page title+specs
       - every dimension/number in the label must be present in the page's
         specs / variant table (title + specs + variants + summary)
       - brand compatibility (label brand must match candidate brand)
       - unique best candidate (no ambiguity)
  4. Dry-run by default. --apply downloads the product images into
     public/uploads/catalogue/<site>/<slug>/ and updates DB rows
     fill-empty only, plus one audit row per product.

Caches: out/search-<site>.json (query -> results) and
out/page-<site>.json (url -> parsed page). Resumable and idempotent.
"""
import importlib.util
import json
import os
import random
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from bs4 import BeautifulSoup

BASE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(BASE, "..", ".."))
OUT_DIR = os.path.join(BASE, "out")
APPLY = "--apply" in sys.argv
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/152.0.0.0 Safari/537.36"}
SITES = [s for s in os.environ.get("SEARCH_SITES", "mwb,benzahra").split(",") if s]
WORKERS = int(os.environ.get("SEARCH_WORKERS", "6"))
LIMIT = int(os.environ.get("SEARCH_LIMIT", "0"))
SAMPLE = int(os.environ.get("SEARCH_SAMPLE", "0"))
QUERY_CACHE = {s: os.path.join(OUT_DIR, f"search-{s}.json") for s in SITES}
PAGE_CACHE = {s: os.path.join(OUT_DIR, f"page-{s}.json") for s in SITES}

_spec = importlib.util.spec_from_file_location("dolibarr_match", os.path.join(BASE, "match.py"))
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

STOP = {
    "DE", "DU", "DES", "LA", "LE", "LES", "EN", "ET", "AU", "AUX", "A", "L", "D",
    "POUR", "AVEC", "SUR", "PAR", "UN", "UNE", "OU", "DANS", "SANS", "TYPE", "REF",
    "REFERENCE", "MM", "CM", "KG", "W", "V", "KW", "HZ", "BTU", "PN", "DN", "X",
    "PCS", "PIECE", "PIECES", "NBR", "LOT", "ENSEMBLE", "DIVERS", "GENRE", "ENV",
}

# Known brand tokens (label side). Candidate brands compared by prefix.
KNOWN_BRANDS = {
    "SOPAL", "SASSI", "PIMTAS", "LUXOR", "ASTRAL", "ASTRALPOOL", "BOSCH", "BAXI",
    "ATLANTIC", "SCIPP", "AMECAP", "KWARTZ", "DURAVIT", "HAYWARD", "TEKA",
    "SANINDUSA", "IDEVIT", "WILO", "ROCA", "LG", "NOBILI", "GEBERIT", "GROHE",
    "SOCYP", "PROPLAST", "PLAST", "PLASTICS", "SFA", "JACOB", "DELABIE", "KOHLER",
    "HANSGROHE", "TRES", "NOFER", "FRANKE", "SMEG", "BEKO", "SIEMENS", "ARISTON",
    "THERMOR", "VAILLANT", "JUNKERS", "IMMERGAS", "DE", "DIETRICH", "DAIKIN",
    "MITSUBISHI", "TOSHIBA", "PANASONIC", "SAMSUNG", "DAB", "KIPSOL", "KRIPSOL",
    "LEO", "SACI", "VALSIR", "EJIM", "SIBEC", "FITNG", "FITTINGS", "SLC",
}


def http_get(url, params=None, timeout=40, data=None):
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers={**UA, "Accept": "text/html,application/xhtml+xml;q=0.9"}, timeout=timeout)
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * (attempt + 1))
                continue
            return r
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(1.5 * (attempt + 1))
    return r


def load_json(path, default):
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def load_picturless():
    sql = (
        "SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM ("
        "SELECT slug, ref, name, brand, supplier_reference, description"
        " FROM storefront_product_view"
        " WHERE submitted_by='system:dolibarr-import' AND image_path=''"
        " ORDER BY ref) t;"
    )
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app", "-At", "-c", sql],
        cwd=BACKEND, capture_output=True, text=True, timeout=120,
    )
    if r.returncode != 0:
        print(r.stderr, file=sys.stderr)
        raise SystemExit("could not export pending products from DB")
    return json.loads(r.stdout.strip() or "[]")


# ---------- normalisation & matching helpers ----------

def norm_text(s):
    s = (s or "").upper()
    for a, b in [("É", "E"), ("È", "E"), ("Ê", "E"), ("Ë", "E"), ("À", "A"), ("Â", "A"),
                 ("Ç", "C"), ("Ô", "O"), ("Î", "I"), ("Ï", "I"), ("Ù", "U"), ("Û", "U"),
                 ("Ø", " "), ("°", " "), ("''", " "), ("'", " "), ("`", " "), ("’", " ")]:
        s = s.replace(a, b)
    s = s.replace(",", ".").replace("–", "-").replace("—", "-").replace("×", "X")
    s = re.sub(r"[^A-Z0-9/.\-]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def words(text):
    out = []
    for t in re.findall(r"[A-Z]{2,}", text):
        if t in STOP or len(t) < 2:
            continue
        if t.isdigit():
            continue
        out.append(t)
    return out


def wmatch(a, b):
    if a == b:
        return True
    m = min(len(a), len(b))
    if m >= 5:
        return a[:5] == b[:5]
    if m >= 4:
        return a[:4] == b[:4]
    return False


def find_dim_tokens(text):
    """Split dimension-ish tokens into two classes:
       pn   -> nominal pressure tokens ('PN10', 'PN 10' -> 'PN10')
       nums -> pure sizes / thicknesses / diameters as normalized numbers
    PN values are kept separate so a size '10' does not match 'PN10'."""
    text = re.sub(r"\bPN\s*(\d+(?:\.\d+)?)", r"PN\1", text)
    pns, nums = set(), set()
    for tok in text.split():
        t = tok.strip("()-;:")
        if not t:
            continue
        m = re.fullmatch(r"PN(\d+(?:\.\d+)?)", t)
        if m:
            pns.add("PN" + (m.group(1).lstrip("0") or "0"))
            continue
        m = re.fullmatch(r"(?:D|DN|Ø)(\d+(?:\.\d+)?)(?:MM|CM)?", t)
        if m:
            nums.add(m.group(1).lstrip("0") or "0")
            continue
        if re.fullmatch(r"\d+(?:\.\d+)?", t):
            n = t.lstrip("0") or "0"
            if "." in n:
                n = n.rstrip("0").rstrip(".")
            nums.add(n)
        elif re.fullmatch(r"\d+(?:\.\d+)?/\d+(?:\.\d+)?", t):
            nums.add(t.replace(".0", ""))
        elif re.fullmatch(r"\d+(?:\.\d+)?X\d+(?:\.\d+)?", t):
            for n in t.split("X"):
                n = n.lstrip("0") or "0"
                if "." in n:
                    n = n.rstrip("0").rstrip(".")
                nums.add(n)
        elif re.fullmatch(r"\d+(?:\.\d+)?(?:MM|CM)", t):
            n = re.match(r"\d+(?:\.\d+)?", t).group(0).lstrip("0") or "0"
            if "." in n:
                n = n.rstrip("0").rstrip(".")
            nums.add(n)
    return pns, nums


def dim_numbers(text):
    return find_dim_tokens(text)


def brand_tokens(text):
    toks = set(re.findall(r"[A-Z]{2,}", text))
    found = set()
    for t in toks:
        if t in KNOWN_BRANDS and t not in {"DE", "DU", "EN", "SUR", "PAR", "LES", "DES"}:
            found.add(t)
        elif len(t) >= 4:
            for b in KNOWN_BRANDS:
                if len(b) >= 4 and t[:len(b)] == b and len(t) <= len(b) + 1:
                    found.add(b)
    return found


def strip_codes(text):
    """Drop alphanumeric reference tokens (mixed letters+digits, len>=5)
    that are not dimension-like."""
    out = []
    for tok in text.split():
        t = tok.strip("()-;:")
        if re.fullmatch(r"[A-Z0-9]+", t) and len(t) >= 5 and re.search(r"[A-Z]", t) and re.search(r"\d", t):
            if not re.fullmatch(r"(?:D|DN|PN)\d+(?:\.\d+)?(?:MM|CM)?", t) and not re.fullmatch(r"\d+(?:\.\d+)?X\d+(?:\.\d+)?", t):
                continue
        out.append(tok)
    return " ".join(out)


def build_queries(row):
    raw = norm_text(row.get("name") or "")
    cleaned = strip_codes(raw)
    L_words = words(cleaned)
    brands = brand_tokens(raw)
    seen = set()
    queries = []

    def add(toks):
        q = " ".join(toks).lower()
        if q and q not in seen:
            seen.add(q)
            queries.append(q)

    branded = [t for t in L_words if t in brands]
    plain = [t for t in L_words if t not in brands]
    if plain:
        add(plain[:6])
        add(plain[:4])
        add(plain[:3])
        add(plain[:2])
    if branded and plain:
        add(branded[:1] + plain[:3])
        add(branded[:1] + plain[:2])
    if not plain and branded:
        add(branded[:1])
    # keep meaningful digits in query when few words
    dims = find_dim_tokens(cleaned)
    all_dims = list(dims[0] | dims[1])
    if L_words and all_dims and len(L_words) <= 3:
        for d in sorted(all_dims, key=len, reverse=True)[:2]:
            if "/" in d or "." not in d:
                add((L_words[:3] + [d])[:4])
    return queries[:5]


# ---------- site search / page parsers ----------

def search_mwb(query, cache):
    if query in cache:
        return cache[query]
    try:
        r = http_get("https://mwb.tn/fr/catalogue/", params={"q": query}, timeout=35)
        s = BeautifulSoup(r.text, "html.parser")
        results = []
        for card in s.select("article.v2-card"):
            a = card.select_one("a.v2-card-image") or card.find("a", href=True)
            img = card.find("img")
            if not a or not a.get("href"):
                continue
            url = a["href"]
            title = (img.get("alt") if img else "") or (a.get("title") or "")
            title = re.sub(r"\s+", " ", title).strip()
            if url not in [x["url"] for x in results]:
                results.append({"title": title, "url": url,
                                "img": (img.get("src") if img else "")})
        cache[query] = results
    except Exception as e:
        cache[query] = []
        print(f"  mwb search error {query!r}: {e}", file=sys.stderr, flush=True)
    return cache[query]


def search_benzahra(query, cache):
    if query in cache:
        return cache[query]
    try:
        r = http_get("https://benzahra.tn/Produits/Catalogue", params={"search": query}, timeout=35)
        s = BeautifulSoup(r.text, "html.parser")
        results = []
        seen = set()
        for a in s.find_all("a", href=True):
            m = re.search(r"/Produits/Article/(\d+)", a["href"])
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            results.append({"title": "", "url": "https://benzahra.tn/Produits/Article/" + m.group(1), "img": ""})
            if len(results) >= 12:
                break
        cache[query] = results
    except Exception as e:
        cache[query] = []
        print(f"  benzahra search error {query!r}: {e}", file=sys.stderr, flush=True)
    return cache[query]


def parse_mwb_page(url, cache):
    if url in cache:
        return cache[url]
    p = {"site": "mwb", "url": url}
    try:
        r = http_get(url, timeout=40)
        s = BeautifulSoup(r.text, "html.parser")
        h1 = s.find("h1")
        title = h1.get_text(" ", strip=True) if h1 else ""
        tables = s.find_all("table")
        specs = tables[0].get_text(" | ", strip=True) if tables else ""
        variants = tables[1].get_text(" | ", strip=True) if len(tables) > 1 else ""
        brand = ""
        ref = ""
        for tr in (tables[0].find_all("tr") if tables else []):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if len(cells) >= 2:
                k = cells[0].upper()
                if k == "MARQUE":
                    brand = cells[1]
                elif k in ("RÉFÉRENCE", "REFERENCE"):
                    ref = cells[1]
        summary_el = s.select_one(".v2-product-summary")
        summary = summary_el.get_text(" ", strip=True) if summary_el else ""
        if not summary:
            md = s.find("meta", attrs={"name": "description"})
            summary = md.get("content", "") if md else ""
        images = []
        gallery = s.select_one(".v2-gallery")
        if gallery:
            for img in gallery.find_all("img"):
                src = img.get("src") or ""
                if src and src not in images:
                    images.append(src)
        p.update({"title": title, "brand": brand, "ref": ref, "specs": specs,
                  "variants": variants, "summary": summary, "images": images})
    except Exception as e:
        print(f"  mwb page error {url}: {e}", file=sys.stderr, flush=True)
        p.update({"title": "", "brand": "", "ref": "", "specs": "", "variants": "",
                  "summary": "", "images": [], "error": True})
    cache[url] = p
    return p


BZ_INDEX = None


def bz_cache_entry(url):
    global BZ_INDEX
    if BZ_INDEX is None:
        BZ_INDEX = {}
        cache = load_json(os.path.join(OUT_DIR, "benzahra-products.json"), [])
        for e in cache if isinstance(cache, list) else []:
            u = (e.get("url") or "").rstrip("/")
            if u:
                BZ_INDEX[u.rsplit("/", 1)[-1]] = e
    m = re.search(r"/Produits/Article/(\d+)", url)
    return BZ_INDEX.get(m.group(1)) if m else None


def parse_bz_page(url, cache):
    if url in cache:
        return cache[url]
    p = {"site": "benzahra", "url": url}
    cached = bz_cache_entry(url)
    if cached:
        own = re.search(r"/Produits/Article/(\d+)", url).group(1)
        imgs = [u for u in (cached.get("images") or []) if f"/Images/Catalogue/{own}/" in u]
        p.update({"title": cached.get("name") or "", "brand": cached.get("brand") or "",
                  "ref": cached.get("ref") or "", "specs": "",
                  "variants": "", "summary": cached.get("description") or "",
                  "images": imgs[:2]})
        cache[url] = p
        return p
    try:
        r = http_get(url, timeout=40)
        s = BeautifulSoup(r.text, "html.parser")
        t = s.title.get_text(" ", strip=True) if s.title else ""
        title = t.split("|")[0].strip()
        text = s.get_text(" ", strip=True)
        m = re.search(r"Marque\s+(\S+)", text)
        brand = m.group(1) if m else ""
        m = re.search(r"Référence\s*[:\-]?\s*(\S+)", text)
        ref = m.group(1) if m else ""
        md = re.search(r"Description\s+(.+?)(?:\s+Un article a été ajouté|$)", text)
        summary = md.group(1).strip()[:1200] if md else ""
        images = []
        for im in s.find_all("img"):
            src = im.get("src") or ""
            if re.search(r"/Images/Catalogue/\d+/\d+_\d+\.jpg", src):
                full = "https://benzahra.tn" + src if src.startswith("/") else src
                if full not in images:
                    images.append(full)
        own = re.search(r"/Produits/Article/(\d+)", url)
        if own and images:
            images = [u for u in images if f"/Images/Catalogue/{own.group(1)}/" in u]
        p.update({"title": title, "brand": brand, "ref": ref, "specs": "",
                  "variants": "", "summary": summary, "images": images[:2]})
    except Exception as e:
        print(f"  benzahra page error {url}: {e}", file=sys.stderr, flush=True)
        p.update({"title": "", "brand": "", "ref": "", "specs": "", "variants": "",
                  "summary": "", "images": [], "error": True})
    cache[url] = p
    return p


# ---------- verification ----------

def evaluate(row, page):
    """Return (ok, score, detail) for a candidate page against the row."""
    label_raw = norm_text(row.get("name") or "")
    label = strip_codes(label_raw)
    L_words = words(label)
    L_brands = brand_tokens(label_raw)
    L_dims = dim_numbers(label)
    title = norm_text(page.get("title") or "")
    brand = norm_text(page.get("brand") or "")
    spec_text = norm_text(" ".join([page.get("title") or "", page.get("brand") or "",
                                    page.get("ref") or "", page.get("specs") or "",
                                    page.get("variants") or "", page.get("summary") or ""]))
    P_words = words(norm_text(" ".join([page.get("title") or "", page.get("specs") or ""])))
    P_dims = dim_numbers(spec_text)

    # brand gate
    if L_brands:
        if brand:
            if not any(wmatch(lb, brand) for lb in L_brands):
                return False, 0.0, f"brand mismatch label={sorted(L_brands)} cand={brand}"
        elif not any(wmatch(lb, tw) for lb in L_brands for tw in words(title)):
            return False, 0.0, f"brand not confirmed label={sorted(L_brands)}"

    if not L_words:
        return False, 0.0, "no label words"

    # word coverage against candidate title+specs
    matched = [w for w in L_words if any(wmatch(w, cw) for cw in P_words)]
    missed = [w for w in L_words if w not in matched]
    coverage = len(matched) / len(L_words)
    p_uniq = []
    for w in P_words:
        if not any(wmatch(w, x) for x in p_uniq):
            p_uniq.append(w)
    containment = len(matched) / min(len(L_words), max(1, len(p_uniq)))
    # jaccard using matched counts
    matched_unique_c = len({next((cw for cw in P_words if wmatch(w, cw)), w) for w in matched})
    union = len(L_words) + len(p_uniq) - matched_unique_c
    jaccard = matched_unique_c / union if union else 0.0

    if coverage < 0.85:
        return False, 0.0, f"word coverage {coverage:.2f} missed={missed}"
    if containment < 0.80:
        return False, 0.0, f"containment {containment:.2f}"
    if jaccard < 0.42:
        return False, 0.0, f"jaccard {jaccard:.2f}"

    # every dimension/number in the label must be present on the candidate page specs
    lpns, lnums = find_dim_tokens(label)
    ppns, pnums = find_dim_tokens(spec_text)
    missing = sorted([("PN", p) for p in lpns - ppns] + [("DIM", n) for n in lnums - pnums])
    if missing:
        return False, 0.0, f"missing dims {missing} label_pn={sorted(lpns)} label_nums={sorted(lnums)}"

    score = coverage + containment + jaccard
    return True, score, f"cov={coverage:.2f} cont={containment:.2f} jac={jaccard:.2f}"


def best_candidate(row, candidates, page_cache, site, parse_fn):
    scored = []
    for c in candidates[:8]:
        page = parse_fn(c["url"], page_cache)
        if not page.get("title") or not page.get("images"):
            continue
        ok, score, detail = evaluate(row, page)
        if ok:
            scored.append((score, page, detail))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.08:
        # ambiguity between two distinct products
        t0 = norm_text(scored[0][1]["title"])
        t1 = norm_text(scored[1][1]["title"])
        if t0 != t1:
            return None
    return scored[0]


# ---------- apply ----------

def sql_str(s):
    return "'" + (s or "").replace("'", "''") + "'"


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    pending = load_picturless()
    print(f"picturless pending: {len(pending)}", flush=True)
    if SAMPLE:
        random.seed(42)
        pending = random.sample(pending, min(SAMPLE, len(pending)))
    if LIMIT:
        pending = pending[:LIMIT]
    qcaches = {s: load_json(QUERY_CACHE[s], {}) for s in SITES}
    pcaches = {s: load_json(PAGE_CACHE[s], {}) for s in SITES}

    def process(row):
        queries = build_queries(row)
        for site in SITES:
            for q in queries:
                if site == "mwb":
                    res = search_mwb(q, qcaches["mwb"])
                    parse_fn, pcache = parse_mwb_page, pcaches["mwb"]
                else:
                    res = search_benzahra(q, qcaches["benzahra"])
                    parse_fn, pcache = parse_bz_page, pcaches["benzahra"]
                if not res:
                    continue
                best = best_candidate(row, res, pcache, site, parse_fn)
                if best:
                    score, page, detail = best
                    return {
                        "site": site, "query": q, "detail": detail, "score": round(score, 3),
                        "title": page["title"], "brand": page.get("brand", ""),
                        "code": page.get("ref", ""), "page_url": page["url"],
                        "image_urls": page["images"][:2], "summary": page.get("summary", "")[:2000],
                        "row": row,
                    }
                # if query returned results but none verified, try shorter query
        return None

    assignments = []
    done = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(process, r): r for r in pending}
        try:
            for fut in as_completed(futs):
                done += 1
                try:
                    res = fut.result()
                except Exception as e:
                    print(f"  worker error: {e}", file=sys.stderr, flush=True)
                    res = None
                if res:
                    assignments.append(res)
                if done % 50 == 0:
                    print(f"  processed {done}/{len(pending)} matched={len(assignments)}", flush=True)
                    for s in SITES:
                        save_json(QUERY_CACHE[s], qcaches[s])
                        save_json(PAGE_CACHE[s], pcaches[s])
        finally:
            for s in SITES:
                save_json(QUERY_CACHE[s], qcaches[s])
                save_json(PAGE_CACHE[s], pcaches[s])

    stats = Counter(a["site"] for a in assignments)
    report = {
        "picturless": len(pending), "assigned": len(assignments),
        "stats_by_site": dict(stats), "apply": APPLY,
    }
    save_json(os.path.join(OUT_DIR, "search-assignments.json"),
              [{**{k: v for k, v in a.items() if k != "row"},
                "slug": a["row"]["slug"], "ref": a["row"]["ref"], "name": a["row"]["name"],
                "had_description": bool((a["row"].get("description") or "").strip())} for a in assignments])
    save_json(os.path.join(OUT_DIR, "search-report.json"), report)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    for a in assignments[:25]:
        r = a["row"]
        print(f"  [{a['site']}] {r['ref']} {r['name'][:58]!r} -> {a['title'][:58]!r} ({a['code']}) | {a['detail']}")

    if not APPLY:
        print("dry-run only: pass --apply to download and update DB", flush=True)
        return 0

    lines = ["BEGIN;"]
    copied = 0
    applied = 0
    for a in assignments:
        r = a["row"]
        slug = r["slug"]
        site = a["site"]
        dest_dir = os.path.join(BACKEND, "public", "uploads", "catalogue", site, slug)
        os.makedirs(dest_dir, exist_ok=True)
        urls = []
        for src in a["image_urls"]:
            fname = re.sub(r"[^A-Za-z0-9._-]+", "-", os.path.basename(src.split("?")[0]))[:80]
            if not fname:
                continue
            dst = os.path.join(dest_dir, fname)
            if not (os.path.isfile(dst) and os.path.getsize(dst) > 0):
                try:
                    rr = requests.get(src, headers={**UA, "Accept": "image/*,*/*;q=0.8"}, timeout=45)
                except Exception as e:
                    print(f"  image skipped {src}: {e}", file=sys.stderr, flush=True)
                    continue
                if rr.status_code != 200 or len(rr.content) == 0:
                    continue
                with open(dst, "wb") as fh:
                    fh.write(rr.content)
                copied += 1
                time.sleep(0.05)
            urls.append(f"/uploads/catalogue/{site}/{slug}/{fname}")
        if not urls:
            continue
        desc = a.get("summary") or ""
        lines.append(
            "UPDATE storefront_product_view SET "
            f"image_path={sql_str(urls[0])}, "
            f"images={sql_str(json.dumps(urls, ensure_ascii=False))}::json, "
            f"additional_images={sql_str(json.dumps(urls[1:], ensure_ascii=False))}::json, "
            f"description=CASE WHEN description='' THEN {sql_str(desc)} ELSE description END, "
            f"technical_info=CASE WHEN technical_info='' THEN {sql_str(desc)} ELSE technical_info END "
            f"WHERE slug={sql_str(slug)} AND image_path='';"
        )
        lines.append(
            "INSERT INTO catalog_audit_log (id, action, target_type, target_slug, actor_id, reason, created_at) "
            f"VALUES (gen_random_uuid(), 'DOLIBARR_PICTURE_ASSIGNED', 'product', {sql_str(slug)}, "
            f"'system:dolibarr-import', {sql_str('Picture+desc from ' + site.upper() + ' ' + a['title'][:60] + ' ref ' + str(a['code']))}, now());"
        )
        applied += 1
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "search-updates.sql"), "w", encoding="utf-8") as f:
        f.write(sql_text)
    proc = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app",
         "-v", "ON_ERROR_STOP=1", "-q"],
        cwd=BACKEND, input=sql_text.encode("utf-8"), capture_output=True, timeout=300,
    )
    if proc.returncode != 0:
        print(proc.stderr.decode("utf-8", "replace")[:2000], file=sys.stderr)
        raise SystemExit("DB update failed (files already copied are harmless, re-run is idempotent)")
    print(f"images downloaded: {copied}, rows applied: {applied}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
