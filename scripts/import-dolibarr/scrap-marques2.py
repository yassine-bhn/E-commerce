#!/usr/bin/env python3
"""Scrape SASSI (sassisrl.it) and IDEVIT (idevit.com.tr) for pending
Dolibarr-imported products still without a picture.

SASSI: BFS-crawl /it/catalogo/ product pages; match by ART variant
codes found in the label / supplier_reference.
IDEVIT: BFS-crawl product-detail pages; match by Stock Code.

Dry-run by default (caches: out/sassi-products.json,
out/idevit-products.json; writes marques2-assignments.json +
marques2-report.json). --apply downloads images into
public/uploads/catalogue/<marque>/<slug>/ and updates DB rows
fill-empty only, plus one audit row per product. Idempotent.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, deque

import requests
from bs4 import BeautifulSoup

BASE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(BASE, "..", ".."))
OUT_DIR = os.path.join(BASE, "out")
APPLY = "--apply" in sys.argv
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/152.0.0.0 Safari/537.36"}
DELAY = 0.15

_spec = importlib.util.spec_from_file_location("dolibarr_match", os.path.join(BASE, "match.py"))
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


def http_get(url, timeout=30):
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


def save_cache(path, data):
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# SASSI
# --------------------------------------------------------------------------- #
SASSI_CACHE = os.path.join(OUT_DIR, "sassi-products.json")


def crawl_sassi():
    products, seen = [], set()
    if os.path.isfile(SASSI_CACHE) and "--refresh" not in sys.argv:
        products = json.load(open(SASSI_CACHE, encoding="utf-8"))
        seen = {p["url"] for p in products}
        print(f"cached SASSI: {len(products)} products (resuming)", flush=True)
    # Targeted crawl: only top-level categories other than
    # accessori-rubinetteria (already largely cached by the first BFS),
    # i.e. bracci-doccia / soffioni / prese / colonne subtrees where the
    # remaining SASSI candidates live.
    seeds = []
    try:
        r0 = http_get("https://www.sassisrl.it/it/catalogo", timeout=45)
        for href in sorted(set(re.findall(r'href="(/it/catalogo/[^"/]+)"', r0.text))):
            if "accessori-rubinetteria" not in href:
                seeds.append("https://www.sassisrl.it" + href)
    except Exception as e:
        print(f"  sassi seed discovery failed: {e}", file=sys.stderr, flush=True)
    if not seeds:
        seeds = ["https://www.sassisrl.it/it/catalogo"]
    print(f"sassi targeted seeds: {seeds}", flush=True)
    queue = deque(seeds)
    while queue and len(seen) < 700:
        url = queue.popleft()
        if url in seen:
            continue
        seen.add(url)
        try:
            r = http_get(url, timeout=45)
        except Exception as e:
            print(f"  sassi fetch failed {url}: {e}", file=sys.stderr, flush=True)
            continue
        if r.status_code != 200:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        img = soup.find("img", attrs={"itemprop": "image"})
        is_product = img is not None and "Varianti" in r.text or (img is not None and "/it/catalogo/" in url and url.count("/") >= 5)
        if is_product:
            codes = set()
            for table in soup.find_all("table"):
                for row in table.find_all("tr")[:40]:
                    cells = row.find_all(["td", "th"])
                    if cells:
                        codes.add(cells[0].get_text(" ", strip=True))
            for tok in re.findall(r"\b\d{3,4}(?:/\d{1,3})?(?:\.\d{1,3})?\b", soup.get_text(" ")):
                codes.add(tok)
            desc_node = soup.select_one("#desc") or soup.select_one("[itemprop=description]")
            desc = desc_node.get_text(" ", strip=True)[:800] if desc_node else ""
            h1 = soup.find("h1")
            products.append({
                "url": url, "name": h1.get_text(" ", strip=True) if h1 else "",
                "image": "https://www.sassisrl.it" + img.get("src") if img.get("src", "").startswith("/") else img.get("src"),
                "description": desc, "codes": sorted(codes),
            })
            if len(products) % 50 == 0:
                print(f"  sassi products {len(products)} (visited {len(seen)})", flush=True)
                save_cache(SASSI_CACHE, products)
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if href.startswith("/") and "/it/catalogo" in href:
                nxt = "https://www.sassisrl.it" + href.split("#")[0].split("?")[0]
                if nxt not in seen and nxt not in queue:
                    queue.append(nxt)
        time.sleep(DELAY)
    save_cache(SASSI_CACHE, products)
    print(f"SASSI catalogue: {len(products)} products (visited {len(seen)})", flush=True)
    return products


# --------------------------------------------------------------------------- #
# IDEVIT
# --------------------------------------------------------------------------- #
IDEVIT_CACHE = os.path.join(OUT_DIR, "idevit-products.json")


def crawl_idevit():
    if os.path.isfile(IDEVIT_CACHE) and "--refresh" not in sys.argv:
        data = json.load(open(IDEVIT_CACHE, encoding="utf-8"))
        print(f"cached IDEVIT: {len(data)} products", flush=True)
        return data
    seeds = ["https://idevit.com.tr/", "https://idevit.com.tr/en"]
    seen, queue, products = set(), deque(seeds), []
    while queue and len(seen) < 600:
        url = queue.popleft()
        if url in seen:
            continue
        seen.add(url)
        try:
            r = http_get(url, timeout=45)
        except Exception as e:
            print(f"  idevit fetch failed {url}: {e}", file=sys.stderr, flush=True)
            continue
        if r.status_code != 200:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        text = soup.get_text(" ", strip=True)
        m = re.search(r"(?:Stock Code|Stok Kodu)\s*[:\-]?\s*([0-9A-Za-z\-]+)", text)
        img = soup.find("img", class_="img-preview-zoom")
        if m and img:
            h1 = soup.find("h1")
            feats = re.search(r"Product Features\s*:\s*([^|]{0,300})", text)
            products.append({
                "url": url, "name": h1.get_text(" ", strip=True) if h1 else (soup.title.get_text(" ", strip=True) if soup.title else ""),
                "stock_code": m.group(1).strip(),
                "image": "https://idevit.com.tr" + img.get("src") if img.get("src", "").startswith("/") else img.get("src"),
                "description": (feats.group(1).strip() if feats else "")[:800],
            })
            if len(products) % 50 == 0:
                print(f"  idevit products {len(products)} (visited {len(seen)})", flush=True)
                save_cache(IDEVIT_CACHE, products)
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if href.startswith("/") and ("product-detail" in href or "products-list" in href):
                nxt = "https://idevit.com.tr" + href.split("#")[0].split("?")[0]
                if nxt not in seen and nxt not in queue:
                    queue.append(nxt)
        time.sleep(DELAY)
    save_cache(IDEVIT_CACHE, products)
    print(f"IDEVIT catalogue: {len(products)} products (visited {len(seen)})", flush=True)
    return products


SASSI_TABLE_CACHE = os.path.join(OUT_DIR, "sassi-table-cache.json")


def fetch_table_codes(url, cache):
    if url in cache:
        return cache[url]
    codes = []
    try:
        r = http_get(url, timeout=45)
        soup = BeautifulSoup(r.text, "html.parser")
        seen = set()
        for table in soup.find_all("table"):
            for row in table.find_all("tr"):
                cells = row.find_all(["td", "th"])
                if cells:
                    v = cells[0].get_text(" ", strip=True)
                    if v and v not in seen:
                        seen.add(v)
                        codes.append(v)
    except Exception as e:
        print(f"  sassi table fetch failed {url}: {e}", file=sys.stderr, flush=True)
    cache[url] = codes
    with open(SASSI_TABLE_CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    time.sleep(DELAY)
    return codes


def sql_str(s):
    return "'" + (s or "").replace("'", "''") + "'"


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    pending = load_picturless()
    only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None
    sassi_rows = [r for r in pending if re.search(r"\bSASSI\b", (r["name"] or "").upper())] if only in (None, "sassi") else []
    idevit_rows = [r for r in pending if re.search(r"\bIDEVIT\b", (r["name"] or "").upper())] if only in (None, "idevit") else []
    print(f"picturless SASSI: {len(sassi_rows)}, IDEVIT: {len(idevit_rows)}", flush=True)
    assignments, stats = [], Counter()

    if sassi_rows:
        catalogue = crawl_sassi()
        table_cache = {}
        if os.path.isfile(SASSI_TABLE_CACHE):
            table_cache = json.load(open(SASSI_TABLE_CACHE, encoding="utf-8"))
        index = {}
        for p in catalogue:
            for code in p["codes"]:
                index.setdefault(M.norm_key(code), []).append(p)
        for row in sassi_rows:
            cand_codes = []
            for tok in re.findall(r"[A-Za-z0-9]+(?:/[A-Za-z0-9]+)?", row["name"] or ""):
                if re.fullmatch(r"\d{3,4}(/\d{1,3})?(\.\d{1,3})?", tok):
                    cand_codes.append(tok)
            sup = (row.get("supplier_reference") or "").strip()
            if sup:
                cand_codes.append(sup)
            chosen = None
            for code in dict.fromkeys(cand_codes):
                hits = index.get(M.norm_key(code), [])
                if hits and len({M.norm_text(h["name"]) for h in hits}) == 1:
                    chosen = sorted(hits, key=lambda h: h["url"])[0]
                    break
            if not chosen:
                # Tier B: base ART number + Italian type keyword in the
                # product name (variant tables live on one family page).
                type_kw = None
                upper = (row["name"] or "").upper()
                for fr, it in [("BRAS", "BRACCIO"), ("POMME", "SOFFIONE"), ("PRISE", "PRESA"),
                               ("COLONNE", "COLONNA"), ("DOUCHETTE", "DOCCETTA"),
                               ("FLEXIBLE", "FLESSIBILE"), ("TUBE", "TUBO")]:
                    if fr in upper:
                        type_kw = it
                        break
                base = None
                mbase = re.match(r"(\d{3,4})", sup or "")
                if mbase:
                    base = mbase.group(1)
                if base and type_kw:
                    cands = [p for p in catalogue
                             if type_kw in p["name"].upper()
                             and any(re.match(r"(\d{3,4})", c) and re.match(r"(\d{3,4})", c).group(1) == base
                                     for c in p["codes"])]
                    # verify on the live page: the true ART page lists the
                    # base code in its variant table first column
                    verified = []
                    for p in sorted(cands, key=lambda h: h["url"])[:10]:
                        tcodes = fetch_table_codes(p["url"], table_cache)
                        if any(re.match(r"(\d{3,4})", c) and re.match(r"(\d{3,4})", c).group(1) == base
                               for c in tcodes):
                            verified.append(p)
                    if len({M.norm_text(c["name"]) for c in verified}) == 1 and verified:
                        chosen = sorted(verified, key=lambda h: h["url"])[0]
            if not chosen:
                stats["SASSI:none"] += 1
                continue
            assignments.append({
                "slug": row["slug"], "ref": row["ref"], "name": row["name"],
                "had_description": bool((row.get("description") or "").strip()),
                "marque": "SASSI", "code": code, "source_name": chosen["name"],
                "tier": "code", "description": chosen["description"][:20000],
                "attributes": {}, "image_urls": [chosen["image"]] if chosen["image"] else [], "pdf_urls": [],
            })
            stats["SASSI:code"] += 1

    if idevit_rows:
        catalogue = crawl_idevit()
        index = {}
        for p in catalogue:
            index.setdefault(M.norm_key(p["stock_code"]), []).append(p)
        for row in idevit_rows:
            seqs = re.findall(r"[A-Za-z0-9]+", row["name"] or "")
            cand_keys = [M.norm_key(t) for t in re.findall(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+", row["name"] or "")]
            for i in range(len(seqs)):
                for span in (2, 3, 4):
                    if i + span <= len(seqs):
                        cand_keys.append(M.norm_key("".join(seqs[i:i + span])))
            sup = (row.get("supplier_reference") or "").strip()
            if sup:
                cand_keys.append(M.norm_key(sup))
            chosen = None
            for k in dict.fromkeys(cand_keys):
                hits = index.get(k, [])
                if hits and len({M.norm_key(h["stock_code"]) for h in hits}) == 1:
                    chosen = sorted(hits, key=lambda h: h["url"])[0]
                    break
            if not chosen:
                # wall-hung bowls: same 4-digit prefix + collection + 'asma' slug
                ln = M.norm_text(row["name"])
                mpre = re.search(r"\b(3\d{3})\b", row["name"] or "")
                coll = "alfa" if "alfa" in ln else "halley" if "halley" in ln else None
                if mpre and coll and ("suspendu" in ln or "cuvette" in ln):
                    cands = [p for p in catalogue
                             if p["stock_code"].startswith(mpre.group(1) + "-")
                             and coll in p["url"] and "asma" in p["url"]]
                    if len({M.norm_key(p["stock_code"]) for p in cands}) == 1 and cands:
                        chosen = sorted(cands, key=lambda h: h["url"])[0]
            if not chosen:
                stats["IDEVIT:none"] += 1
                continue
            assignments.append({
                "slug": row["slug"], "ref": row["ref"], "name": row["name"],
                "had_description": bool((row.get("description") or "").strip()),
                "marque": "IDEVIT", "code": chosen["stock_code"], "source_name": chosen["name"],
                "tier": "code", "description": chosen["description"][:20000],
                "attributes": {}, "image_urls": [chosen["image"]] if chosen["image"] else [], "pdf_urls": [],
            })
            stats["IDEVIT:code"] += 1

    report = {
        "sassi_candidates": len(sassi_rows), "idevit_candidates": len(idevit_rows),
        "assigned": len(assignments),
        "description_filled": sum(1 for a in assignments if not a["had_description"] and a["description"].strip()),
        "stats": dict(stats), "apply": APPLY,
    }
    with open(os.path.join(OUT_DIR, "marques2-assignments.json"), "w", encoding="utf-8") as f:
        json.dump(assignments, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "marques2-report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    for a in assignments[:16]:
        print(f"  [{a['marque']}] {a['ref']} {a['name'][:55]!r} -> {a['source_name'][:55]!r} code={a['code']}")

    if not APPLY:
        print("dry-run only: pass --apply to download files and update DB", flush=True)
        return 0

    lines = ["BEGIN;"]
    copied = 0
    for a in assignments:
        slug = a["slug"]
        key = a["marque"].lower()
        dest_dir = os.path.join(BACKEND, "public", "uploads", "catalogue", key, slug)
        os.makedirs(dest_dir, exist_ok=True)
        urls = []
        for src in a["image_urls"]:
            fname = os.path.basename(src.split("?")[0])
            dst = os.path.join(dest_dir, fname)
            if not (os.path.isfile(dst) and os.path.getsize(dst) > 0):
                try:
                    r = http_get(src, timeout=45)
                except Exception as e:
                    print(f"  image download skipped {src}: {e}", file=sys.stderr, flush=True)
                    continue
                if r.status_code != 200 or len(r.content) == 0:
                    continue
                with open(dst, "wb") as fh:
                    fh.write(r.content)
                copied += 1
                time.sleep(DELAY)
            urls.append(f"/uploads/catalogue/{key}/{slug}/{fname}")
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
            f"'system:dolibarr-import', {sql_str('Picture+desc from ' + a['marque'] + ' code ' + str(a['code']) + ' ref ' + a['ref'])}, now());"
        )
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "marques2-updates.sql"), "w", encoding="utf-8") as f:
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
