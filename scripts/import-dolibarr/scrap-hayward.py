#!/usr/bin/env python3
"""Scrape Hayward France (hayward.fr) for pending Dolibarr-imported
products still without a picture.

Crawls the 80 catalogue pages from the site sitemap (cache:
out/hayward-pages.json), indexes variant references found on each
page with their block image, then matches picturless products by
exact reference code extracted from the label (unique page+image).
Fiche technique = the page's PDF documents. Dry-run by default;
--apply downloads images/PDFs into
public/uploads/catalogue/hayward/<slug>/ and updates DB rows
fill-empty only, plus one audit row per product. Idempotent.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter

import requests
from bs4 import BeautifulSoup

BASE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(BASE, "..", ".."))
OUT_DIR = os.path.join(BASE, "out")
APPLY = "--apply" in sys.argv
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/152.0.0.0 Safari/537.36"}
DELAY = 0.15
CACHE = os.path.join(OUT_DIR, "hayward-pages.json")
SITEMAP = "https://www.hayward.fr/sitemap.xml"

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


def candidate_codes(row):
    name = row["name"] or ""
    codes = []
    for tok in re.findall(r"[A-Za-z]{1,4}\d{2,}[A-Za-z0-9]*", name):
        codes.append(tok)
    for tok in re.findall(r"\b\d{4}\b", name):
        codes.append(tok)
    for tok in re.findall(r"\b[A-Z]\d{3}\b", name.upper()):
        codes.append(tok)
    return list(dict.fromkeys(codes))


def is_candidate(row):
    if "HAYWARD" in (row["name"] or "").upper():
        return True
    return bool(re.search(r"\b(S\d{3}T\d{4}|SP\d{4}XE\w*|AQR-?FLO\w*|SX\d{3}[A-Z]*)\b", row["name"] or "", re.I))


def parse_page(url, text, wanted_codes):
    soup = BeautifulSoup(text, "html.parser")
    h1 = soup.find("h1")
    name = h1.get_text(" ", strip=True) if h1 else ""
    desc = ""
    for sel in [".product-description", "#product-description", ".entry-content", "main p"]:
        node = soup.select_one(sel)
        if node and len(node.get_text(" ", strip=True)) > 40:
            desc = node.get_text(" ", strip=True)[:800]
            break
    pdfs = [a["href"] for a in soup.find_all("a", href=True) if ".pdf" in a["href"]]
    variants = {}
    for code in wanted_codes:
        pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(code) + r"(?![A-Za-z0-9])", re.I)
        for node in soup.find_all(string=pat):
            cur = node.parent
            img = None
            for _ in range(6):
                if cur is None:
                    break
                im = cur.find("img", src=re.compile(r"cdn\.hayward\.fr"))
                if im:
                    img = im.get("src")
                    break
                cur = cur.parent
            if img:
                variants[code] = img
                break
    return {"url": url, "name": name, "description": desc,
            "pdf_urls": list(dict.fromkeys(pdfs))[:2], "variants": variants}


def crawl_hayward(wanted_codes):
    r = http_get(SITEMAP, timeout=45)
    urls = sorted({u for u in re.findall(r"<loc>([^<]+)</loc>", r.text) if "/catalog/" in u})
    print(f"hayward catalogue urls: {len(urls)}", flush=True)
    pages = []
    for i, u in enumerate(urls):
        try:
            rr = http_get(u, timeout=45)
            if rr.status_code == 200:
                pages.append(parse_page(u, rr.text, wanted_codes))
        except Exception as e:
            print(f"  hayward fetch failed {u}: {e}", file=sys.stderr, flush=True)
        if (i + 1) % 20 == 0:
            print(f"  hayward pages {i + 1}/{len(urls)}", flush=True)
        time.sleep(DELAY)
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(pages, f, ensure_ascii=False)
    print(f"hayward catalogue cached: {len(pages)} pages", flush=True)
    return pages


def sql_str(s):
    return "'" + (s or "").replace("'", "''") + "'"


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    pending_all = load_picturless()
    pending = [r for r in pending_all if is_candidate(r)]
    print(f"picturless HAYWARD candidates: {len(pending)}", flush=True)
    wanted = set()
    for row in pending:
        wanted.update(candidate_codes(row))

    if os.path.isfile(CACHE) and "--refresh" not in sys.argv:
        pages = json.load(open(CACHE, encoding="utf-8"))
        print(f"cached hayward pages: {len(pages)}", flush=True)
    else:
        pages = crawl_hayward(wanted)

    # code (upper) -> list of (page, image)
    index = {}
    for p in pages:
        for code, img in (p.get("variants") or {}).items():
            index.setdefault(code.upper(), []).append((p, img))

    assignments, stats = [], Counter()
    for row in pending:
        chosen = None
        for code in candidate_codes(row):
            hits = index.get(code.upper(), [])
            imgs = {img for _, img in hits}
            if len(imgs) == 1 and hits:
                chosen = (hits[0][0], hits[0][1], code)
                break
            if len(imgs) > 1:
                stats["ambiguous"] += 1
                break
        if not chosen:
            stats["none"] += 1
            continue
        page, img, code = chosen
        assignments.append({
            "slug": row["slug"], "ref": row["ref"], "name": row["name"],
            "had_description": bool((row.get("description") or "").strip()),
            "marque": "HAYWARD", "code": code, "source_name": page["name"],
            "tier": "code", "description": page["description"][:20000],
            "attributes": {}, "image_urls": [img], "pdf_urls": page["pdf_urls"],
        })
        stats["code"] += 1

    report = {
        "hayward_candidates": len(pending), "assigned": len(assignments),
        "description_filled": sum(1 for a in assignments if not a["had_description"] and a["description"].strip()),
        "with_fiche_pdf": sum(1 for a in assignments if a["pdf_urls"]),
        "stats": dict(stats), "apply": APPLY,
    }
    with open(os.path.join(OUT_DIR, "hayward-assignments.json"), "w", encoding="utf-8") as f:
        json.dump(assignments, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "hayward-report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    for a in assignments[:14]:
        print(f"  {a['ref']} {a['name'][:55]!r} -> {a['source_name'][:55]!r} code={a['code']} pdfs={len(a['pdf_urls'])}")

    if not APPLY:
        print("dry-run only: pass --apply to download files and update DB", flush=True)
        return 0

    lines = ["BEGIN;"]
    copied_img = copied_pdf = 0
    for a in assignments:
        slug = a["slug"]
        dest_dir = os.path.join(BACKEND, "public", "uploads", "catalogue", "hayward", slug)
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
                copied_img += 1
                time.sleep(DELAY)
            urls.append(f"/uploads/catalogue/hayward/{slug}/{fname}")
        if not urls:
            continue
        pdf_json = []
        for pdf in a["pdf_urls"]:
            fname = os.path.basename(pdf.split("?")[0])
            dst = os.path.join(dest_dir, fname)
            if not (os.path.isfile(dst) and os.path.getsize(dst) > 0):
                try:
                    r = http_get(pdf, timeout=60)
                except Exception as e:
                    print(f"  pdf skipped {pdf}: {e}", file=sys.stderr, flush=True)
                    continue
                if r.status_code != 200 or not r.content.startswith(b"%PDF"):
                    continue
                with open(dst, "wb") as fh:
                    fh.write(r.content)
                copied_pdf += 1
                time.sleep(DELAY)
            pdf_json.append({"name": "Fiche technique", "url": f"/uploads/catalogue/hayward/{slug}/{fname}", "type": "pdf"})
        lines.append(
            "UPDATE storefront_product_view SET "
            f"image_path={sql_str(urls[0])}, "
            f"images={sql_str(json.dumps(urls, ensure_ascii=False))}::json, "
            f"additional_images={sql_str(json.dumps(urls[1:], ensure_ascii=False))}::json, "
            f"description=CASE WHEN description='' THEN {sql_str(a['description'])} ELSE description END, "
            f"technical_info=CASE WHEN technical_info='' THEN {sql_str(a['description'])} ELSE technical_info END, "
            f"downloads=CASE WHEN downloads::text='[]' AND {sql_str(json.dumps(pdf_json))}::text<>'[]' THEN {sql_str(json.dumps(pdf_json, ensure_ascii=False))}::json ELSE downloads END "
            f"WHERE slug={sql_str(slug)} AND image_path='';"
        )
        lines.append(
            "INSERT INTO catalog_audit_log (id, action, target_type, target_slug, actor_id, reason, created_at) "
            f"VALUES (gen_random_uuid(), 'DOLIBARR_PICTURE_ASSIGNED', 'product', {sql_str(slug)}, "
            f"'system:dolibarr-import', {sql_str('Picture+desc from HAYWARD code ' + str(a['code']) + ' ref ' + a['ref'])}, now());"
        )
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "hayward-updates.sql"), "w", encoding="utf-8") as f:
        f.write(sql_text)
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app",
         "-v", "ON_ERROR_STOP=1", "-q"],
        cwd=BACKEND, input=sql_text.encode("utf-8"), capture_output=True, timeout=300,
    )
    if r.returncode != 0:
        print(r.stderr.decode("utf-8", "replace")[:2000], file=sys.stderr)
        raise SystemExit("DB update failed (files already copied are harmless, re-run is idempotent)")
    print(f"images downloaded: {copied_img}, PDFs downloaded: {copied_pdf}, DB updated", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
