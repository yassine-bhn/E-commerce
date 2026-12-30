#!/usr/bin/env python3
"""Scrape Benzahra (benzahra.tn, Comptoir Ben Zahra) for pending
Dolibarr-imported products still without a picture.

Crawls /Produits/Catalogue?IdC=* category pages -> /Produits/Article/*
pages (cache: out/benzahra-products.json). Matching is strict name
matching only: >=0.90 token containment and >=0.55 jaccard between
the cleaned French label and the Benzahra article name, no size
conflict, marque compatible, unique best candidate — the article
picture belongs to that exact product or it is skipped.
Dry-run by default; --apply downloads images into
public/uploads/catalogue/benzahra/<slug>/ and updates DB rows
fill-empty only, plus one audit row per product. Idempotent.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict

import requests
from bs4 import BeautifulSoup

BASE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(BASE, "..", ".."))
OUT_DIR = os.path.join(BASE, "out")
APPLY = "--apply" in sys.argv
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/152.0.0.0 Safari/537.36"}
DELAY = 0.12
CACHE = os.path.join(OUT_DIR, "benzahra-products.json")

_spec = importlib.util.spec_from_file_location("dolibarr_match", os.path.join(BASE, "match.py"))
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


def http_get(url, timeout=45, accept="text/html,application/xhtml+xml;q=0.9"):
    for attempt in range(3):
        try:
            r = requests.get(url, headers={**UA, "Accept": accept}, timeout=timeout)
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


def parse_article(url, soup):
    text = soup.get_text(" ", strip=True)
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    name = title.split("|")[0].strip()
    m = re.search(r"Marque\s+(\S+)", text)
    brand = m.group(1) if m else ""
    m = re.search(r"Référence\s*[:\-]?\s*(\S+)", text)
    ref = m.group(1) if m else ""
    md = re.search(r"Description\s+(.+?)(?:\s+Un article a été ajouté|$)", text)
    desc = md.group(1).strip()[:800] if md else ""
    imgs = []
    for im in soup.find_all("img"):
        src = im.get("src") or ""
        if re.search(r"/Images/Catalogue/\d+/\d+_\d+\.jpg", src):
            full = "https://benzahra.tn" + src if src.startswith("/") else src
            if full not in imgs:
                imgs.append(full)
    return {"url": url, "name": name, "brand": brand, "ref": ref,
            "description": desc, "images": imgs[:3]}


def crawl_benzahra():
    products, seen_articles = [], set()
    if os.path.isfile(CACHE) and "--refresh" not in sys.argv:
        products = json.load(open(CACHE, encoding="utf-8"))
        seen_articles = {p["url"] for p in products}
        print(f"cached Benzahra: {len(products)} products (resuming)", flush=True)
    home = http_get("https://benzahra.tn/", timeout=45)
    idcs = sorted(set(re.findall(r"Catalogue\?IdC=(\d+)", home.text)))
    print(f"Benzahra categories: {len(idcs)}", flush=True)
    article_urls = []
    seen_urls = set(seen_articles)
    for idc in idcs:
        try:
            r = http_get(f"https://benzahra.tn/Produits/Catalogue?IdC={idc}", timeout=45)
        except Exception as e:
            print(f"  benzahra cat {idc} failed: {e}", file=sys.stderr, flush=True)
            continue
        for aid in sorted(set(re.findall(r"/Produits/Article/(\d+)", r.text))):
            u = f"https://benzahra.tn/Produits/Article/{aid}"
            if u not in seen_urls:
                seen_urls.add(u)
                article_urls.append(u)
        time.sleep(DELAY)
    print(f"Benzahra article urls to fetch: {len(article_urls)}", flush=True)
    for i, u in enumerate(article_urls):
        try:
            r = http_get(u, timeout=45)
            if r.status_code == 200:
                p = parse_article(u, BeautifulSoup(r.text, "html.parser"))
                if p["name"] and p["images"]:
                    products.append(p)
        except Exception as e:
            print(f"  benzahra article failed {u}: {e}", file=sys.stderr, flush=True)
        if (i + 1) % 50 == 0:
            print(f"  benzahra {i + 1}/{len(article_urls)}", flush=True)
            os.makedirs(OUT_DIR, exist_ok=True)
            with open(CACHE, "w", encoding="utf-8") as f:
                json.dump(products, f, ensure_ascii=False)
        time.sleep(DELAY)
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False)
    print(f"Benzahra catalogue: {len(products)} products with images", flush=True)
    return products


KNOWN_BRANDS = {
    "sopal", "ejim", "nobili", "sanindusa", "cbm", "geberit", "grohe", "duravit",
    "teka", "sassi", "pimtas", "luxor", "hayward", "astral", "astralpool", "bosch",
    "baxi", "atlantic", "scipp", "amecap", "kwartz", "idevit", "wilo",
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
    if "--from-cache" in sys.argv and os.path.isfile(CACHE):
        catalogue = json.load(open(CACHE, encoding="utf-8"))
        print(f"Benzahra from cache: {len(catalogue)} products (crawl skipped)", flush=True)
    else:
        catalogue = crawl_benzahra()
    brand_words = set(KNOWN_BRANDS)
    for p in catalogue:
        if p.get("brand"):
            brand_words.update(M.norm_text(p["brand"]).split())
    entries = []
    postings = defaultdict(list)
    for p in catalogue:
        base_clean = clean_name(M.norm_text(p["name"]), brand_words)
        e = {**p, "base_clean": base_clean, "tokens": token_set(base_clean),
             "sizes": size_tokens(M.norm_text(p["name"])),
             "brand_norm": M.norm_text(p["brand"])}
        entries.append(e)
    for i, e in enumerate(entries):
        for tok in e["tokens"]:
            postings[tok].append(i)
    print(f"Benzahra entries indexed: {len(entries)}", flush=True)

    assignments, stats = [], Counter()
    for row in pending:
        label_norm = M.norm_text(row["name"])
        label_brands = {b for b in KNOWN_BRANDS if re.search(r"(^| )" + re.escape(b) + r"( |$)", label_norm)}
        label_clean = clean_name(label_norm, brand_words)
        lt = token_set(label_clean)
        lsizes = size_tokens(label_norm)
        chosen = None
        if lt:
            counter = Counter()
            for tok in lt:
                for i in postings.get(tok, []):
                    counter[i] += 1
            scored = []
            for i, overlap in counter.items():
                if overlap < 2 and overlap < len(lt):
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
                    chosen = scored[0][2]
        if not chosen:
            stats["none"] += 1
            continue
        assignments.append({
            "slug": row["slug"], "ref": row["ref"], "name": row["name"],
            "had_description": bool((row.get("description") or "").strip()),
            "marque": "BENZAHRA", "code": chosen["ref"], "source_name": chosen["name"],
            "tier": "name", "description": chosen["description"][:20000],
            "attributes": {}, "image_urls": chosen["images"], "pdf_urls": [],
        })
        stats["name"] += 1

    report = {
        "picturless": len(pending), "benzahra_catalogue": len(catalogue),
        "assigned": len(assignments),
        "description_filled": sum(1 for a in assignments if not a["had_description"] and a["description"].strip()),
        "stats": dict(stats), "apply": APPLY,
    }
    with open(os.path.join(OUT_DIR, "benzahra-assignments.json"), "w", encoding="utf-8") as f:
        json.dump(assignments, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "benzahra-report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    for a in assignments[:16]:
        print(f"  {a['ref']} {a['name'][:55]!r} -> {a['source_name'][:55]!r} ref={a['code']}")

    if not APPLY:
        print("dry-run only: pass --apply to download files and update DB", flush=True)
        return 0

    lines = ["BEGIN;"]
    copied = 0
    for a in assignments:
        slug = a["slug"]
        dest_dir = os.path.join(BACKEND, "public", "uploads", "catalogue", "benzahra", slug)
        os.makedirs(dest_dir, exist_ok=True)
        urls = []
        own = re.search(r"/(\d+)/\d+_\d+\.jpg", a["image_urls"][0]) if a["image_urls"] else None
        srcs = [u for u in a["image_urls"] if own and f"/{own.group(1)}/" in u] or a["image_urls"][:1]
        for src in srcs:
            fname = os.path.basename(src.split("?")[0])
            dst = os.path.join(dest_dir, fname)
            if not (os.path.isfile(dst) and os.path.getsize(dst) > 0):
                try:
                    r = http_get(src, timeout=45, accept="image/*,*/*;q=0.8")
                except Exception as e:
                    print(f"  image skipped {src}: {e}", file=sys.stderr, flush=True)
                    continue
                if r.status_code != 200 or len(r.content) == 0:
                    continue
                with open(dst, "wb") as fh:
                    fh.write(r.content)
                copied += 1
                time.sleep(DELAY)
            urls.append(f"/uploads/catalogue/benzahra/{slug}/{fname}")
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
            f"'system:dolibarr-import', {sql_str('Picture+desc from BENZAHRA ' + a['source_name'][:60] + ' ref ' + a['ref'])}, now());"
        )
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "benzahra-updates.sql"), "w", encoding="utf-8") as f:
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
