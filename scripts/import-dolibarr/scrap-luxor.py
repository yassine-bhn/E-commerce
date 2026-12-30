#!/usr/bin/env python3
"""Scrape Luxor (luxor.it WooCommerce Store API) for pending
Dolibarr-imported products still without a picture.

Matching is by product code: codes are extracted from the French
label (e.g. CD1210/1) and searched via the Store API; a result is
accepted when its SKU matches the code (or its base before '/')
uniquely. Fiche technique = PDF attachments found on the matched
product page. Dry-run by default (search cache:
out/luxor-search-cache.json); --apply downloads images/PDFs into
public/uploads/catalogue/luxor/<slug>/ and updates DB rows
fill-empty only, plus one audit row per product. Idempotent.
"""
import html as html_lib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(BASE, "..", ".."))
OUT_DIR = os.path.join(BASE, "out")
APPLY = "--apply" in sys.argv
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/152.0.0.0 Safari/537.36"}
DELAY = 0.15
API = "https://luxor.it/wp-json/wc/store/v1/products"
CACHE = os.path.join(OUT_DIR, "luxor-search-cache.json")
PDF_CACHE = os.path.join(OUT_DIR, "luxor-pdf-cache.json")

_spec = importlib.util.spec_from_file_location("dolibarr_match", os.path.join(BASE, "match.py"))
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


def http_get(url, timeout=45):
    for attempt in range(3):
        try:
            r = requests.get(url, headers={**UA, "Accept": "application/json, text/html;q=0.9"}, timeout=timeout)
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
        " AND name ILIKE '%LUXOR%' ORDER BY ref) t;"
    )
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app", "-At", "-c", sql],
        cwd=BACKEND, capture_output=True, text=True, timeout=120,
    )
    if r.returncode != 0:
        print(r.stderr, file=sys.stderr)
        raise SystemExit("could not export pending products from DB")
    return json.loads(r.stdout.strip() or "[]")


def search_code(code, cache):
    if code in cache:
        return cache[code]
    results = []
    try:
        r = http_get(f"{API}?per_page=10&search={requests.utils.quote(code)}")
        if r.status_code == 200 and isinstance(r.json(), list):
            results = r.json()
    except Exception as e:
        print(f"  luxor search failed {code}: {e}", file=sys.stderr, flush=True)
    cache[code] = results
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    time.sleep(DELAY)
    return results


def find_pdfs(permalink, cache):
    if permalink in cache:
        return cache[permalink]
    pdfs = []
    try:
        r = http_get(permalink, timeout=45)
        picked = []
        for href, inner in re.findall(r'<a[^>]+href="([^"]+\.pdf[^"]*)"[^>]*>(.*?)</a>', r.text, re.I | re.S):
            label = re.sub(r"<[^>]+>", " ", inner).lower()
            if any(k in label or k in href.lower() for k in ("scheda", "tecnica", "datasheet", "data sheet", "download", "scarica", "catalog")):
                picked.append(href)
        pdfs = list(dict.fromkeys(picked))[:2]
    except Exception as e:
        print(f"  luxor fiche fetch failed {permalink}: {e}", file=sys.stderr, flush=True)
    cache[permalink] = pdfs
    with open(PDF_CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    return pdfs


def sql_str(s):
    return "'" + (s or "").replace("'", "''") + "'"


def candidate_codes(row):
    codes = []
    for tok in re.findall(r"[A-Za-z]{1,4}\d{2,}[A-Za-z0-9/\.\-]*", row["name"] or ""):
        codes.append(tok.strip("/-"))
        base = tok.split("/")[0]
        if base != tok:
            codes.append(base)
    sup = (row.get("supplier_reference") or "").strip()
    if sup and not sup.upper().startswith("LUX0"):
        codes.append(sup)
    # dedupe preserving order, longest first (most specific)
    uniq = list(dict.fromkeys(codes))
    return sorted(uniq, key=len, reverse=True)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    pending = load_picturless()
    print(f"picturless LUXOR: {len(pending)}", flush=True)
    cache = {}
    if os.path.isfile(CACHE):
        cache = json.load(open(CACHE, encoding="utf-8"))
    pdf_cache = {}
    if os.path.isfile(PDF_CACHE):
        pdf_cache = json.load(open(PDF_CACHE, encoding="utf-8"))

    assignments, stats = [], Counter()
    for row in pending:
        chosen, used_code = None, None
        for code in candidate_codes(row):
            results = search_code(code, cache)
            key = M.norm_key(code)
            base = M.norm_key(code.split("/")[0])
            exact = [p for p in results if p.get("sku") and M.norm_key(p["sku"]) == key]
            base_hits = [p for p in results if p.get("sku") and M.norm_key(p["sku"]) == base]
            pick = exact or base_hits
            # unique by product id
            uniq = {p["id"]: p for p in pick}
            if len(uniq) == 1:
                chosen = next(iter(uniq.values()))
                used_code = code
                break
            if len(uniq) > 1:
                stats["ambiguous"] += 1
                break
        if not chosen:
            stats["none"] += 1
            continue
        images = [i.get("src") for i in (chosen.get("images") or []) if i.get("src")]
        if not images:
            stats["no_image"] += 1
            continue
        desc = M.strip_html(html_lib.unescape(chosen.get("short_description") or ""))
        if not desc:
            desc = M.strip_html(html_lib.unescape(chosen.get("description") or ""))
        pdfs = find_pdfs(chosen.get("permalink") or "", pdf_cache) if chosen.get("permalink") else []
        assignments.append({
            "slug": row["slug"], "ref": row["ref"], "name": row["name"],
            "had_description": bool((row.get("description") or "").strip()),
            "marque": "LUXOR", "code": used_code, "sku": chosen.get("sku"),
            "source_name": html_lib.unescape(chosen.get("name") or ""),
            "tier": "code", "description": desc[:20000],
            "attributes": {
                a.get("name"): ", ".join(t.get("name") or "" for t in (a.get("terms") or []))
                for a in (chosen.get("attributes") or []) if a.get("name")
            },
            "image_urls": images[:4], "pdf_urls": pdfs,
        })
        stats["code"] += 1

    report = {
        "luxor_candidates": len(pending), "assigned": len(assignments),
        "description_filled": sum(1 for a in assignments if not a["had_description"] and a["description"].strip()),
        "with_fiche_pdf": sum(1 for a in assignments if a["pdf_urls"]),
        "stats": dict(stats), "apply": APPLY,
    }
    with open(os.path.join(OUT_DIR, "luxor-assignments.json"), "w", encoding="utf-8") as f:
        json.dump(assignments, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "luxor-report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    for a in assignments[:14]:
        print(f"  {a['ref']} {a['name'][:55]!r} -> {a['source_name'][:55]!r} sku={a['sku']} code={a['code']} pdfs={len(a['pdf_urls'])}")

    if not APPLY:
        print("dry-run only: pass --apply to download files and update DB", flush=True)
        return 0

    lines = ["BEGIN;"]
    copied_img = copied_pdf = 0
    for a in assignments:
        slug = a["slug"]
        dest_dir = os.path.join(BACKEND, "public", "uploads", "catalogue", "luxor", slug)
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
            urls.append(f"/uploads/catalogue/luxor/{slug}/{fname}")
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
            pdf_json.append({"name": "Fiche technique", "url": f"/uploads/catalogue/luxor/{slug}/{fname}", "type": "pdf"})
        chars = [{"label": str(k), "value": str(v)[:255]} for k, v in (a["attributes"] or {}).items()]
        lines.append(
            "UPDATE storefront_product_view SET "
            f"image_path={sql_str(urls[0])}, "
            f"images={sql_str(json.dumps(urls, ensure_ascii=False))}::json, "
            f"additional_images={sql_str(json.dumps(urls[1:], ensure_ascii=False))}::json, "
            f"description=CASE WHEN description='' THEN {sql_str(a['description'])} ELSE description END, "
            f"technical_info=CASE WHEN technical_info='' THEN {sql_str(a['description'])} ELSE technical_info END, "
            f"downloads=CASE WHEN downloads::text='[]' AND {sql_str(json.dumps(pdf_json))}::text<>'[]' THEN {sql_str(json.dumps(pdf_json, ensure_ascii=False))}::json ELSE downloads END, "
            f"attributes=CASE WHEN attributes::text='{{}}' THEN {sql_str(json.dumps(a['attributes'] or {}, ensure_ascii=False))}::json ELSE attributes END, "
            f"characteristics=CASE WHEN characteristics::text='[]' THEN {sql_str(json.dumps(chars, ensure_ascii=False))}::json ELSE characteristics END "
            f"WHERE slug={sql_str(slug)} AND image_path='';"
        )
        lines.append(
            "INSERT INTO catalog_audit_log (id, action, target_type, target_slug, actor_id, reason, created_at) "
            f"VALUES (gen_random_uuid(), 'DOLIBARR_PICTURE_ASSIGNED', 'product', {sql_str(slug)}, "
            f"'system:dolibarr-import', {sql_str('Picture+desc from LUXOR sku ' + str(a['sku']) + ' ref ' + a['ref'])}, now());"
        )
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "luxor-updates.sql"), "w", encoding="utf-8") as f:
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
