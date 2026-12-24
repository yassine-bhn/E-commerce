#!/usr/bin/env python3
"""Scrape SCPS.tn catalogue (WooCommerce Store API) and assign pictures,
descriptions and fiche-technique PDFs to pending Dolibarr-imported
products that still have no picture.

Dry-run by default: crawls/caches the SCPS catalogue
(out/scps-products.json), matches conservatively (brand-compatible
name containment or exact code token, unique best candidate), fetches
matched product pages only to find fiche-technique PDFs, and writes
out/scps-assignments.json + out/scps-report.json. Copies/downloads
nothing into the app and writes no DB rows.

With --apply: downloads images/PDFs into
public/uploads/catalogue/scps/<slug>/ and updates the DB rows
fill-empty only (image_path, description, technical_info, downloads,
attributes/characteristics), plus one audit row per product.
Idempotent: only products still missing a picture are considered.
"""
import difflib
import html as html_lib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(BASE, "..", ".."))
OUT_DIR = os.path.join(BASE, "out")
APPLY = "--apply" in sys.argv
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/152.0.0.0 Safari/537.36"}
API = "https://www.scps.tn/wp-json/wc/store/v1/products"
CATALOG_CACHE = os.path.join(OUT_DIR, "scps-products.json")
PDF_CACHE = os.path.join(OUT_DIR, "scps-pdf-cache.json")
DELAY = 0.15

_spec = importlib.util.spec_from_file_location("dolibarr_match", os.path.join(BASE, "match.py"))
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


def http_get(url, timeout=30):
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


def crawl_catalogue():
    if os.path.isfile(CATALOG_CACHE) and "--refresh" not in sys.argv:
        data = json.load(open(CATALOG_CACHE, encoding="utf-8"))
        print(f"cached SCPS catalogue: {len(data)} products")
        return data
    products, page = [], 1
    while True:
        r = http_get(f"{API}?per_page=100&page={page}")
        batch = r.json()
        if not batch:
            break
        products.extend(batch)
        total_pages = int(r.headers.get("X-WP-TotalPages") or page)
        print(f"  page {page}/{total_pages}: {len(batch)} products")
        if page >= total_pages:
            break
        page += 1
        time.sleep(DELAY)
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(CATALOG_CACHE, "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False)
    print(f"SCPS catalogue: {len(products)} products cached")
    return products


def load_pending_without_picture():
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


def product_brand(p, marques_norm):
    for attr in p.get("attributes") or []:
        if attr.get("taxonomy") == "pa_marques":
            terms = [t.get("name") or "" for t in attr.get("terms") or [] if t.get("name")]
            if terms:
                return terms[0]
    name = html_lib.unescape(p.get("name") or "")
    if "–" in name:
        tail = name.rsplit("–", 1)[-1].strip()
        # SCPS names are usually "<product> – <Brand>"; accept a short
        # alphabetic tail as the brand even without a marques attribute.
        if tail and len(tail.split()) <= 2 and not any(c.isdigit() for c in tail):
            return tail
    return ""


def base_name(p, brand):
    name = html_lib.unescape(p.get("name") or "")
    if brand and "–" in name and name.rsplit("–", 1)[-1].strip().lower() == brand.lower():
        name = name.rsplit("–", 1)[0].strip()
    return name


def token_set(text_norm):
    return {t for t in text_norm.split()
            if (len(t) >= 4 and t not in {"avec", "pour"}) or (t.isdigit() and len(t) >= 3)}


def clean_label(label, brand_words):
    toks = []
    for tok in M.norm_text(label).split():
        if tok in brand_words:
            continue
        if len(tok) >= 4 and any(c.isdigit() for c in tok) and any(c.isalpha() for c in tok) \
                and not re.search(r"\d+(mm|cm|kw|w|v|hz|btu)$", tok):
            continue
        toks.append(tok)
    return " ".join(toks)


def valid_code_key(key):
    if len(key) < 5 or not any(c.isdigit() for c in key):
        return False
    if re.fullmatch(r"\d+(x\d+)+", key) or re.fullmatch(r"\d+(mm|cm|kw|hz|btu|litres?|kg|v|w)", key):
        return False  # dimensions (20x20, 12000btu), not supplier codes
    if any(c.isalpha() for c in key):
        return True
    return len(key) >= 8


def find_fiche_pdfs(permalink, cache):
    if permalink in cache:
        return cache[permalink]
    pdfs = []
    try:
        r = http_get(permalink, timeout=45)
        text = r.text
        anchors = re.findall(r'<a[^>]+href="([^"]+\.pdf[^"]*)"[^>]*>(.*?)</a>', text, re.I | re.S)
        picked = []
        for href, inner in anchors:
            label = re.sub(r"<[^>]+>", " ", inner).lower()
            blob = href.lower()
            if any(k in label or k in blob for k in ("fiche", "technique", "download", "document", "notice", "catalogue")):
                picked.append(href)
        if not picked:
            m = re.search(r"fiche technique", text, re.I)
            if m:
                window = text[m.start():m.start() + 4000]
                picked = re.findall(r'href="([^"]+\.pdf[^"]*)"', window, re.I)
        pdfs = list(dict.fromkeys(picked))[:2]
    except Exception as e:
        print(f"  fiche fetch failed {permalink}: {e}", file=sys.stderr)
    cache[permalink] = pdfs
    return pdfs


KNOWN_BRAND_WORDS = [
    "baxi", "geberit", "grohe", "duravit", "teka", "sassi", "ejim", "kwartz",
    "henkel", "pattex", "tangit", "idevit", "kludi", "paffoni", "jika", "ferplast",
    "bosch", "hayward", "wilo", "astral", "luxor", "amecap", "scipp", "pimtas",
    "sopal", "nobili", "nobilis", "sanindusa", "hjm", "daikin", "mitsubishi",
]


def label_brand_norms(label_norm):
    return {b for b in KNOWN_BRAND_WORDS if re.search(r"(^| )" + re.escape(b) + r"( |$)", label_norm)}


def sql_str(s):
    return "'" + (s or "").replace("'", "''") + "'"


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    catalogue = crawl_catalogue()
    pending = load_pending_without_picture()
    print(f"pending without picture: {len(pending)}")

    marques = set()
    for p in catalogue:
        b = product_brand(p, set())
        if b:
            marques.add(b)
    marques_norm = {M.norm_text(b): b for b in marques}
    print(f"SCPS marques found: {len(marques)}")

    entries = []
    postings = defaultdict(list)
    for p in catalogue:
        brand = product_brand(p, set(marques_norm))
        bname = base_name(p, brand)
        text_norm = M.norm_text(bname)
        toks = token_set(text_norm)
        code_tokens = set()
        for src in [p.get("slug") or "", p.get("sku") or "", bname]:
            for t in re.findall(r"[A-Za-z0-9]+", html_lib.unescape(src)):
                code_tokens.add(M.norm_key(t))
        entry = {
            "id": p.get("id"), "slug": p.get("slug"), "permalink": p.get("permalink"),
            "name": html_lib.unescape(p.get("name") or ""), "base_name": bname,
            "brand": brand, "text_norm": text_norm, "tokens": toks,
            "code_tokens": code_tokens,
            "images": [i.get("src") for i in (p.get("images") or []) if i.get("src")],
            "description": M.strip_html(html_lib.unescape(p.get("short_description") or "")),
            "description_long": M.strip_html(html_lib.unescape(p.get("description") or "")),
            "attributes": {
                a.get("name"): ", ".join(t.get("name") or "" for t in (a.get("terms") or []))
                for a in (p.get("attributes") or []) if a.get("name")
            },
        }
        if entry["images"]:
            entries.append(entry)
    for i, e in enumerate(entries):
        for tok in e["tokens"]:
            postings[tok].append(i)
    print(f"SCPS entries with images: {len(entries)}")

    brand_words = set()
    for bnorm in marques_norm:
        brand_words.update(bnorm.split())
    brand_words.update({"sopal", "nobili", "sanindusa", "cbm", "ejim", "geberit", "grohe", "duravit"})

    pdf_cache = {}
    if os.path.isfile(PDF_CACHE):
        pdf_cache = json.load(open(PDF_CACHE, encoding="utf-8"))

    assignments = []
    stats = Counter()
    for row in pending:
        label = row["name"] or ""
        label_norm = M.norm_text(label)
        # brand detected in label (catalogue marques)
        detected_brand = None
        for bnorm, bname in marques_norm.items():
            if bnorm and re.search(r"(^| )" + re.escape(bnorm) + r"( |$)", label_norm):
                detected_brand = bname
                break
        # code tier
        seqs = [s for s in re.findall(r"[A-Za-z0-9]+", label) if len(s) >= 2]
        code_keys = set()
        for i in range(len(seqs)):
            for span in (1, 2, 3):
                if i + span > len(seqs):
                    break
                k = M.norm_key("".join(seqs[i:i + span]))
                if valid_code_key(k):
                    code_keys.add(k)
        chosen, tier, score = None, "none", 0.0
        lb_norms = label_brand_norms(label_norm)
        code_hits = [e for e in entries if code_keys & e["code_tokens"]
                     and (not detected_brand or not e["brand"] or M.norm_text(e["brand"]) == M.norm_text(detected_brand))
                     and (not e["brand"] or not lb_norms or M.norm_text(e["brand"]) in lb_norms)]
        code_folders = {e["id"] for e in code_hits}
        if len(code_folders) == 1 and code_hits:
            chosen, tier, score = code_hits[0], "code", 1.0
        else:
            # name tier via posting index
            label_clean = clean_label(label, brand_words)
            lt = token_set(label_clean)
            if len(label_clean) >= 8 and lt:
                counter = Counter()
                for tok in lt:
                    for i in postings.get(tok, []):
                        counter[i] += 1
                scored = []
                for i, overlap in counter.items():
                    if overlap < 2 and overlap < len(lt):
                        continue
                    e = entries[i]
                    if detected_brand and e["brand"] and M.norm_text(e["brand"]) != M.norm_text(detected_brand):
                        continue
                    if e["brand"] and lb_norms and M.norm_text(e["brand"]) not in lb_norms:
                        continue
                    inter = overlap
                    containment = inter / min(len(lt), len(e["tokens"])) if e["tokens"] else 0
                    jaccard = inter / len(lt | e["tokens"]) if e["tokens"] else 0
                    ratio = difflib.SequenceMatcher(None, label_clean, e["text_norm"]).ratio()
                    ok = containment >= 0.85 and jaccard >= 0.40 and (ratio >= 0.70 or containment >= 0.95)
                    scored.append((max(ratio, containment), ok, e))
                scored.sort(key=lambda x: -x[0])
                if scored and scored[0][1] and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.05 or scored[1][0] < 0.85):
                    chosen, tier, score = scored[0][2], "name", round(scored[0][0], 3)
        if not chosen:
            stats["none"] += 1
            continue
        pdfs = find_fiche_pdfs(chosen["permalink"], pdf_cache)
        if len(pdf_cache) % 25 == 0:
            with open(PDF_CACHE, "w", encoding="utf-8") as f:
                json.dump(pdf_cache, f, ensure_ascii=False)
        desc = chosen["description"] or chosen["description_long"]
        assignments.append({
            "slug": row["slug"], "ref": row["ref"], "name": label,
            "had_description": bool((row.get("description") or "").strip()),
            "scps_id": chosen["id"], "scps_name": chosen["name"], "scps_slug": chosen["slug"],
            "scps_brand": chosen["brand"], "tier": tier, "score": score,
            "description": desc[:20000],
            "attributes": chosen["attributes"],
            "image_urls": chosen["images"][:4],
            "pdf_urls": pdfs,
            "permalink": chosen["permalink"],
        })
        stats[tier] += 1

    with open(PDF_CACHE, "w", encoding="utf-8") as f:
        json.dump(pdf_cache, f, ensure_ascii=False)
    with open(os.path.join(OUT_DIR, "scps-assignments.json"), "w", encoding="utf-8") as f:
        json.dump(assignments, f, ensure_ascii=False, indent=1)
    report = {
        "pending_without_picture": len(pending),
        "scps_catalogue_products": len(catalogue),
        "assigned": len(assignments),
        "with_description_after": sum(1 for a in assignments if a["had_description"] or a["description"].strip()),
        "description_filled": sum(1 for a in assignments if not a["had_description"] and a["description"].strip()),
        "with_fiche_pdf": sum(1 for a in assignments if a["pdf_urls"]),
        "still_without_picture": len(pending) - len(assignments),
        "by_tier": dict(stats),
        "apply": APPLY,
    }
    with open(os.path.join(OUT_DIR, "scps-report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    for a in assignments[:14]:
        print(f"  [{a['tier']}] {a['ref']} {a['name'][:58]!r} -> SCPS {a['scps_name'][:58]!r} "
              f"brand={a['scps_brand']} pdfs={len(a['pdf_urls'])} desc={len(a['description'])}")

    if not APPLY:
        print("dry-run only: pass --apply to download files and update DB")
        return 0

    session = requests.Session()
    lines = ["BEGIN;"]
    copied_img = copied_pdf = 0
    for a in assignments:
        slug = a["slug"]
        dest_dir = os.path.join(BACKEND, "public", "uploads", "catalogue", "scps", slug)
        os.makedirs(dest_dir, exist_ok=True)
        urls, dests = [], []
        seen_stems = set()
        for src in a["image_urls"]:
            stem = re.sub(r"-\d+x\d+(?=\.[a-z0-9]+$)", "", os.path.basename(src).lower())
            if stem in seen_stems:
                continue
            seen_stems.add(stem)
            fname = os.path.basename(src.split("?")[0])
            dst = os.path.join(dest_dir, fname)
            if not (os.path.isfile(dst) and os.path.getsize(dst) > 0):
                r = http_get(src, timeout=45)
                if r.status_code != 200 or len(r.content) == 0:
                    continue
                with open(dst, "wb") as fh:
                    fh.write(r.content)
                copied_img += 1
                time.sleep(DELAY)
            urls.append(f"/uploads/catalogue/scps/{slug}/{fname}")
            dests.append(dst)
        if not urls:
            continue
        pdf_json = []
        for pdf in a["pdf_urls"]:
            fname = os.path.basename(pdf.split("?")[0])
            dst = os.path.join(dest_dir, fname)
            if not (os.path.isfile(dst) and os.path.getsize(dst) > 0):
                r = http_get(pdf, timeout=60)
                if r.status_code != 200 or len(r.content) == 0:
                    continue
                with open(dst, "wb") as fh:
                    fh.write(r.content)
                copied_pdf += 1
                time.sleep(DELAY)
            pdf_json.append({"name": "Fiche technique", "url": f"/uploads/catalogue/scps/{slug}/{fname}", "type": "pdf"})
        chars = [{"label": str(k), "value": str(v)[:255]} for k, v in (a["attributes"] or {}).items()]
        lines.append(
            "UPDATE storefront_product_view SET "
            f"image_path={sql_str(urls[0])}, "
            f"images={sql_str(json.dumps(urls, ensure_ascii=False))}::json, "
            f"additional_images={sql_str(json.dumps(urls[1:], ensure_ascii=False))}::json, "
            f"description=CASE WHEN description='' THEN {sql_str(a['description'])} ELSE description END, "
            f"technical_info=CASE WHEN technical_info='' THEN {sql_str(a['description'])} ELSE technical_info END, "
            f"downloads=CASE WHEN downloads::text='[]' THEN {sql_str(json.dumps(pdf_json, ensure_ascii=False))}::json ELSE downloads END, "
            f"attributes=CASE WHEN attributes::text='{{}}' THEN {sql_str(json.dumps(a['attributes'] or {}, ensure_ascii=False))}::json ELSE attributes END, "
            f"characteristics=CASE WHEN characteristics::text='[]' THEN {sql_str(json.dumps(chars, ensure_ascii=False))}::json ELSE characteristics END "
            f"WHERE slug={sql_str(slug)} AND image_path='';"
        )
        lines.append(
            "INSERT INTO catalog_audit_log (id, action, target_type, target_slug, actor_id, reason, created_at) "
            f"VALUES (gen_random_uuid(), 'DOLIBARR_PICTURE_ASSIGNED', 'product', {sql_str(slug)}, "
            f"'system:dolibarr-import', {sql_str('Picture+desc from SCPS #' + str(a['scps_id']) + ' via ' + a['tier'] + ' ref ' + a['ref'])}, now());"
        )
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "scps-updates.sql"), "w", encoding="utf-8") as f:
        f.write(sql_text)
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app",
         "-v", "ON_ERROR_STOP=1", "-q"],
        cwd=BACKEND, input=sql_text.encode("utf-8"), capture_output=True, timeout=300,
    )
    if r.returncode != 0:
        print(r.stderr.decode("utf-8", "replace")[:2000], file=sys.stderr)
        raise SystemExit("DB update failed (files already copied are harmless, re-run is idempotent)")
    print(f"images downloaded: {copied_img}, PDFs downloaded: {copied_pdf}, DB updated for SCPS assignments")
    return 0


if __name__ == "__main__":
    sys.exit(main())
