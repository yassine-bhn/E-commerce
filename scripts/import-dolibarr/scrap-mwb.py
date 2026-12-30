#!/usr/bin/env python3
"""Scrape MWB Trading (mwb.tn) for pending Dolibarr-imported products
still without a picture, matching only exact products:

  Tier A: MWB reference (suffix of the H1, e.g. JCU3005) equals a code
          extracted from the Dolibarr label / supplier_reference.
  Tier B: strict name match — >=0.90 token containment and >=0.55
          jaccard between the cleaned French label and the MWB base
          name (brand+ref suffix removed), no size conflict, brand
          compatible, unique best candidate.

Crawls the sanitaire/chauffage/electricite/outillage/climatisation/
piscine famille subtrees (cache: out/mwb-products.json).
Dry-run by default; --apply downloads images into
public/uploads/catalogue/mwb/<slug>/ and updates DB rows fill-empty
only, plus one audit row per product. Idempotent.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict, deque

import requests
from bs4 import BeautifulSoup

BASE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(BASE, "..", ".."))
OUT_DIR = os.path.join(BASE, "out")
APPLY = "--apply" in sys.argv
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/152.0.0.0 Safari/537.36"}
DELAY = 0.12
CACHE = os.path.join(OUT_DIR, "mwb-products.json")
ROOT_KEYWORDS = ("sanitaire", "plomberie", "chauffage", "electricite", "outillage",
                 "climatisation", "piscine", "quincaillerie")

_spec = importlib.util.spec_from_file_location("dolibarr_match", os.path.join(BASE, "match.py"))
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


def http_get(url, timeout=45):
    for attempt in range(3):
        try:
            r = requests.get(url, headers={**UA, "Accept": "text/html,application/xhtml+xml;q=0.9"}, timeout=timeout)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(2 ** attempt)
                continue
            return r
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    return r


def load_picturless():
    sql = (
        "SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM ("
        "SELECT slug, ref, name, brand, supplier_reference, ean, description,"
        " technical_info, attributes, colors, characteristics, downloads"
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


def parse_product(url, soup):
    h1 = soup.find("h1")
    name = h1.get_text(" ", strip=True) if h1 else ""
    brand, ref, base = "", "", name
    if "—" in name:
        base, suffix = name.rsplit("—", 1)
        base = base.strip()
        parts = suffix.strip().split()
        if parts:
            brand = parts[0]
            ref = " ".join(parts[1:]).strip()
    main = soup.find("main") or soup
    imgs = []
    for im in main.find_all("img"):
        src = im.get("src") or im.get("data-src") or ""
        alt = im.get("alt") or ""
        if "mwb-photos/display--" in src and alt and M.norm_text(alt) in M.norm_text(name):
            if src not in imgs:
                imgs.append(src)
    if not imgs:
        for im in main.find_all("img"):
            src = im.get("src") or im.get("data-src") or ""
            if "-photo-" in src and src not in imgs:
                imgs.append(src)
    desc = ""
    for sel in ["[class*=description]", "[id*=description]", ".product-content", "main section"]:
        node = soup.select_one(sel)
        if node:
            txt = node.get_text(" ", strip=True)
            if len(txt) > 60:
                desc = txt[:800]
                break
    if not desc:
        meta = soup.find("meta", attrs={"name": "description"})
        desc = (meta.get("content") or "").strip()[:800] if meta else ""
    desc = re.sub(r"[\u0600-\u06FF]+", " ", desc)
    desc = re.sub(r"\s+", " ", desc).strip()
    return {"url": url, "name": name, "base_name": base, "brand": brand, "ref": ref,
            "description": desc, "images": imgs[:3]}


def crawl_mwb():
    products, seen_products = [], set()
    if os.path.isfile(CACHE):
        products = json.load(open(CACHE, encoding="utf-8"))
        seen_products = {p["url"] for p in products}
        print(f"resuming MWB cache: {len(products)} products", flush=True)
    home = http_get("https://mwb.tn/fr/", timeout=45)
    prefixes = [p for p in os.environ.get("MWB_ROOT_PREFIXES", "sanitaire-plomberie").split(",") if p]
    roots = set()
    for href in re.findall(r'href="(https://mwb\.tn/fr/famille/([^"/]+)/[^"]*)"', home.text):
        if any(href[1].startswith(p) for p in prefixes):
            roots.add(href[0])
    print(f"MWB roots: {len(roots)}", flush=True)
    seen, queue = set(seen_products), deque(sorted(roots))
    # also seed each root famille page itself
    while queue and len(seen) < 6000:
        url = queue.popleft()
        if url in seen:
            continue
        seen.add(url)
        try:
            r = http_get(url, timeout=45)
        except Exception as e:
            print(f"  mwb fetch failed {url}: {e}", file=sys.stderr, flush=True)
            continue
        if r.status_code != 200:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        if "/fr/produit/" in url:
            p = parse_product(url, soup)
            if p["name"] and p["images"] and url not in seen_products:
                products.append(p)
                seen_products.add(url)
                if len(products) % 50 == 0:
                    print(f"  mwb products {len(products)} (visited {len(seen)})", flush=True)
                    os.makedirs(OUT_DIR, exist_ok=True)
                    with open(CACHE, "w", encoding="utf-8") as f:
                        json.dump(products, f, ensure_ascii=False)
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if href.startswith("https://mwb.tn/fr/famille/") or href.startswith("https://mwb.tn/fr/produit/"):
                clean = href.split("#")[0].split("?")[0] if "/produit/" in href else href.split("#")[0]
                if clean not in seen and clean not in queue:
                    queue.append(clean)
            elif "page" in href and "/fr/famille/" in href:
                clean = href.split("#")[0]
                if clean not in seen and clean not in queue:
                    queue.append(clean)
        time.sleep(DELAY)
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False)
    print(f"MWB catalogue: {len(products)} products (visited {len(seen)})", flush=True)
    return products


KNOWN_BRANDS = {
    "sopal", "ejim", "nobili", "sanindusa", "cbm", "geberit", "grohe", "duravit",
    "teka", "sassi", "pimtas", "luxor", "hayward", "astral", "astralpool", "bosch",
    "baxi", "atlantic", "scipp", "amecap", "kwartz", "idevit", "wilo", "dac",
}


def token_set(text_norm):
    return {t for t in text_norm.split()
            if (len(t) >= 3 and t not in {"avec", "pour", "les", "des", "aux", "sur", "par"})
            or (t.isdigit() and len(t) >= 2)}


def size_tokens(text_norm):
    sizes = {t for t in text_norm.split() if t.isdigit() and len(t) <= 4}
    sizes.update(re.findall(r"\d{1,4}x\d{1,4}", text_norm))
    return sizes


def clean_name(text_norm, brand_words):
    toks = []
    for tok in text_norm.split():
        if tok in brand_words:
            continue
        if len(tok) >= 4 and any(c.isdigit() for c in tok) and any(c.isalpha() for c in tok) \
                and not re.search(r"\d+(mm|cm|kw|w|v|hz|btu)$", tok) and not re.fullmatch(r"\d+x\d+", tok):
            continue
        toks.append(tok)
    return " ".join(toks)


def sql_str(s):
    return "'" + (s or "").replace("'", "''") + "'"


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    pending = load_picturless()
    print(f"picturless pending: {len(pending)}", flush=True)
    catalogue = crawl_mwb()
    brand_words = set(KNOWN_BRANDS)
    for p in catalogue:
        if p.get("brand"):
            brand_words.update(M.norm_text(p["brand"]).split())
    entries = []
    postings = defaultdict(list)
    ref_index = defaultdict(list)
    for p in catalogue:
        base_clean = clean_name(M.norm_text(p["base_name"]), brand_words)
        e = {**p, "base_clean": base_clean, "tokens": token_set(base_clean),
             "sizes": size_tokens(M.norm_text(p["base_name"])),
             "brand_norm": M.norm_text(p["brand"]),
             "ref_key": M.norm_key(p["ref"])}
        entries.append(e)
        if e["ref_key"]:
            ref_index[e["ref_key"]].append(e)
    for i, e in enumerate(entries):
        for tok in e["tokens"]:
            postings[tok].append(i)
    print(f"MWB entries indexed: {len(entries)}", flush=True)

    assignments, stats = [], Counter()
    for row in pending:
        label_norm = M.norm_text(row["name"])
        label_brands = {b for b in KNOWN_BRANDS if re.search(r"(^| )" + re.escape(b) + r"( |$)", label_norm)}
        chosen, tier = None, None
        # Tier A: exact MWB ref in label / supplier_reference
        cand_codes = []
        for tok in re.findall(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+", row["name"] or ""):
            cand_codes.append(tok)
        for tok in re.findall(r"[A-Za-z]{1,5}\d{3,}[A-Za-z0-9]*", row["name"] or ""):
            cand_codes.append(tok)
        if row.get("supplier_reference"):
            cand_codes.append(row["supplier_reference"])
        for code in dict.fromkeys(cand_codes):
            nk = M.norm_key(code)
            if len(nk) < 4 or (nk.isdigit() and len(nk) < 6):
                continue  # short numeric fragments (0.4-0.8 -> 40) are not references
            hits = ref_index.get(nk, [])
            uniq = {M.norm_key(h["base_name"]) for h in hits}
            if hits and len(uniq) == 1:
                chosen, tier = hits[0], "ref"
                break
        # Tier B: strict name match
        if not chosen:
            label_clean = clean_name(label_norm, brand_words)
            lt = token_set(label_clean)
            lsizes = size_tokens(label_norm)
            if lt:
                counter = Counter()
                for tok in lt:
                    for i in postings.get(tok, []):
                        counter[i] += 1
                scored = []
                for i, overlap in counter.items():
                    if overlap < 2:
                        continue
                    e = entries[i]
                    if e["brand_norm"] and label_brands and e["brand_norm"] not in label_brands:
                        continue
                    if lsizes and e["sizes"] and lsizes.isdisjoint(e["sizes"]):
                        continue
                    if lsizes and not e["sizes"] and any(t.isdigit() and int(t) >= 20 for t in lsizes):
                        continue  # label specifies a diameter the entry name cannot confirm
                    containment = overlap / min(len(lt), len(e["tokens"])) if e["tokens"] else 0
                    jaccard = overlap / len(lt | e["tokens"]) if e["tokens"] else 0
                    thr_c = 0.95 if (e["brand_norm"] and not label_brands) else 0.90
                    ok = containment >= thr_c and jaccard >= 0.55
                    scored.append((containment, ok, e))
                scored.sort(key=lambda x: -x[0])
                if scored and scored[0][1]:
                    second = next((s for s in scored[1:] if s[2]["base_clean"] != scored[0][2]["base_clean"]), None)
                    if second is None or scored[0][0] - second[0] >= 0.05 or second[0] < 0.90:
                        chosen, tier = scored[0][2], "name"
        if not chosen:
            stats["none"] += 1
            continue
        assignments.append({
            "slug": row["slug"], "ref": row["ref"], "name": row["name"],
            "had_description": bool((row.get("description") or "").strip()),
            "marque": "MWB", "code": chosen["ref"], "source_name": chosen["name"],
            "tier": tier, "description": chosen["description"][:20000],
            "attributes": {}, "image_urls": chosen["images"], "pdf_urls": [],
        })
        stats[tier] += 1

    report = {
        "picturless": len(pending), "mwb_catalogue": len(catalogue),
        "assigned": len(assignments),
        "description_filled": sum(1 for a in assignments if not a["had_description"] and a["description"].strip()),
        "stats": dict(stats), "apply": APPLY,
    }
    with open(os.path.join(OUT_DIR, "mwb-assignments.json"), "w", encoding="utf-8") as f:
        json.dump(assignments, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "mwb-report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    for a in assignments[:16]:
        print(f"  [{a['tier']}] {a['ref']} {a['name'][:55]!r} -> {a['source_name'][:55]!r} ref={a['code']}")

    if not APPLY:
        print("dry-run only: pass --apply to download files and update DB", flush=True)
        return 0

    lines = ["BEGIN;"]
    copied = 0
    for a in assignments:
        slug = a["slug"]
        dest_dir = os.path.join(BACKEND, "public", "uploads", "catalogue", "mwb", slug)
        os.makedirs(dest_dir, exist_ok=True)
        urls = []
        for src in a["image_urls"]:
            fname = os.path.basename(src.split("?")[0])
            dst = os.path.join(dest_dir, fname)
            if not (os.path.isfile(dst) and os.path.getsize(dst) > 0):
                try:
                    r = http_get(src, timeout=45)
                except Exception as e:
                    print(f"  image skipped {src}: {e}", file=sys.stderr, flush=True)
                    continue
                if r.status_code != 200 or len(r.content) == 0:
                    continue
                with open(dst, "wb") as fh:
                    fh.write(r.content)
                copied += 1
                time.sleep(DELAY)
            urls.append(f"/uploads/catalogue/mwb/{slug}/{fname}")
        if not urls:
            continue
        lines.append(
            "UPDATE storefront_product_view SET "
            f"image_path={sql_str(urls[0])}, "
            f"images={sql_str(json.dumps(urls, ensure_ascii=False))}::json, "
            f"additional_images={sql_str(json.dumps(urls[1:], ensure_ascii=False))}::json, "
            f"description=CASE WHEN description='' THEN {sql_str(a['description'])} ELSE description END, "
            f"technical_info=CASE WHEN technical_info='' THEN {sql_str(a['description'])} ELSE technical_info END "
            f"WHERE slug={sql_str(slug)} AND image_path='';"
        )
        lines.append(
            "INSERT INTO catalog_audit_log (id, action, target_type, target_slug, actor_id, reason, created_at) "
            f"VALUES (gen_random_uuid(), 'DOLIBARR_PICTURE_ASSIGNED', 'product', {sql_str(slug)}, "
            f"'system:dolibarr-import', {sql_str('Picture+desc from MWB ' + a['source_name'][:60] + ' ref ' + a['ref'])}, now());"
        )
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "mwb-updates.sql"), "w", encoding="utf-8") as f:
        f.write(sql_text)
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app",
         "-v", "ON_ERROR_STOP=1", "-q"],
        cwd=BACKEND, input=sql_text.encode("utf-8"), capture_output=True, timeout=300,
    )
    if r.returncode != 0:
        print(r.stderr.decode("utf-8", "replace")[:2000], file=sys.stderr)
        raise SystemExit("DB update failed (files already copied are harmless, re-run is idempotent)")
    print(f"images downloaded: {copied}, DB updated", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
