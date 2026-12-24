#!/usr/bin/env python3
"""Scrape EJIM (ejim.tn, PrestaShop) and TEKA/Strohm (strohm-teka.com)
for pending Dolibarr-imported products still without a picture.

EJIM: crawl the PrestaShop category listings (cached in
out/ejim-products.json), match by conservative name containment
(brand EJIM is required in the Dolibarr label).
TEKA: product pages are addressable by reference
(/en/strohm-products/{ref}-en/); the ref is extracted from the label
or the TEKA-prefixed supplier_reference. Fiche technique = the
product-specific get_pdf download when present.

Dry-run by default (writes out/marques-assignments.json +
out/marques-report.json). With --apply: downloads images/PDFs into
public/uploads/catalogue/<marque>/<slug>/ and updates DB rows
fill-empty only, plus one audit row per product. Idempotent.
"""
import difflib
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
DELAY = 0.15

import importlib.util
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


EJIM_STOP = {"avec", "pour", "les", "des", "aux", "sur", "par", "plus", "the", "with", "and", "for"}
EJIM_ABBR = {"plas": "plastique", "plst": "plastique", "siph": "siphon"}


def expand_abbr(text_norm):
    return " ".join(EJIM_ABBR.get(t, t) for t in text_norm.split())


def token_set_ejim(text_norm):
    return {t for t in text_norm.split()
            if (len(t) >= 3 and t not in EJIM_STOP) or (t.isdigit() and len(t) >= 2)}


def size_tokens(text_norm):
    sizes = {t for t in text_norm.split() if t.isdigit() and 2 <= len(t) <= 3}
    sizes.update(re.findall(r"\d{2,4}x\d{2,4}", text_norm))
    return sizes


def name_score(label_clean, lt, entry_text_norm, entry_tokens):
    if not entry_tokens or not lt:
        return 0.0, False
    inter = len(lt & entry_tokens)
    containment = inter / min(len(lt), len(entry_tokens))
    jaccard = inter / len(lt | entry_tokens)
    ratio = difflib.SequenceMatcher(None, label_clean, entry_text_norm).ratio()
    ok = containment >= 0.85 and jaccard >= 0.40 and (ratio >= 0.70 or containment >= 0.95)
    return max(ratio, containment), ok


# --------------------------------------------------------------------------- #
# EJIM (PrestaShop)
# --------------------------------------------------------------------------- #
EJIM_CACHE = os.path.join(OUT_DIR, "ejim-products.json")
EJIM_CATEGORIES = [
    "https://ejim.tn/10-wc", "https://ejim.tn/11-salle-de-bain",
    "https://ejim.tn/12-cuisine", "https://ejim.tn/13-canalisation",
    "https://ejim.tn/14-abattants", "https://ejim.tn/15-mecanismes-de-chasse",
    "https://ejim.tn/16-flotteurs", "https://ejim.tn/17-accessoires-",
]


def crawl_ejim():
    if os.path.isfile(EJIM_CACHE) and "--refresh" not in sys.argv:
        data = json.load(open(EJIM_CACHE, encoding="utf-8"))
        print(f"cached EJIM catalogue: {len(data)} products")
        return data
    urls = []
    seen = set()
    for cat in EJIM_CATEGORIES:
        page = 1
        while page <= 30:
            url = cat if page == 1 else f"{cat}?p={page}"
            try:
                r = http_get(url, timeout=45)
            except Exception as e:
                print(f"  ejim listing failed {url}: {e}", file=sys.stderr)
                break
            found = re.findall(r'href="(https://ejim\.tn/[^"]+/(\d+)-[a-z0-9\-]+\.html)"', r.text)
            new = [u for u, _ in found if u not in seen]
            if not new:
                break
            for u in new:
                seen.add(u)
                urls.append(u)
            page += 1
            time.sleep(DELAY)
    print(f"EJIM product urls: {len(urls)}")
    products = []
    for i, url in enumerate(urls):
        try:
            r = http_get(url, timeout=45)
        except Exception as e:
            print(f"  ejim product failed {url}: {e}", file=sys.stderr)
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        h1 = soup.find("h1")
        name = h1.get_text(" ", strip=True) if h1 else ""
        mref = re.search(r"Référence\s*:?\s*([A-Za-z0-9]+)", soup.get_text(" ", strip=True))
        ref = mref.group(1) if mref else ""
        desc = ""
        node = soup.select_one("#product-description") or soup.select_one("[itemprop=description]") \
            or soup.select_one(".product-description")
        if node:
            lines = [ln.strip() for ln in node.get_text("\n").splitlines() if ln.strip()]
            lines = [ln for ln in lines if not re.search(r"[\u0600-\u06FF]", ln)]
            desc = " ".join(lines[:2])[:600] if lines else ""
        imgs = []
        for u in re.findall(r'(?:src|data-src|content)="(https://ejim\.tn/[^"]+-large_default/[^"]+)"', r.text):
            if u not in imgs:
                imgs.append(u)
        if not imgs:
            og = re.findall(r'property="og:image" content="([^"]+)"', r.text)
            imgs = og[:1]
        if name and imgs:
            products.append({"url": url, "name": name, "ref": ref, "description": desc, "images": imgs[:4]})
        if (i + 1) % 100 == 0:
            print(f"  ejim products {i + 1}/{len(urls)}")
        time.sleep(DELAY)
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(EJIM_CACHE, "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False)
    print(f"EJIM catalogue cached: {len(products)} products with images")
    return products


# --------------------------------------------------------------------------- #
# TEKA (Strohm)
# --------------------------------------------------------------------------- #
TEKA_CACHE = os.path.join(OUT_DIR, "teka-cache.json")


def fetch_teka(code, cache):
    if code in cache:
        return cache[code]
    result = None
    url = f"https://strohm-teka.com/en/strohm-products/{code.lower()}-en/"
    try:
        r = http_get(url, timeout=45)
        if r.status_code == 200 and code.lower() in r.text.lower():
            soup = BeautifulSoup(r.text, "html.parser")
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            imgs = []
            for u in re.findall(r'https://[^"\s]+\.(?:jpg|jpeg|png|webp)', r.text):
                if code.lower() in u.lower() and u not in imgs:
                    imgs.append(u)
            desc = ""
            specs = []
            for node in soup.find_all(string=re.compile(r"Technical specifications", re.I)):
                ul = node.find_parent(["div", "section"])
                if ul:
                    specs = [li.get_text(" ", strip=True) for li in ul.find_all("li") if li.get_text(strip=True)]
                if specs:
                    break
            if specs:
                desc = " ".join(f"• {s}" for s in specs)[:2000]
            else:
                meta = soup.find("meta", attrs={"name": "description"})
                desc = (meta.get("content") or "").strip() if meta else ""
            pdfs = []
            for a in soup.find_all("a", href=True):
                if "get_pdf" in a["href"]:
                    pdfs.append(a["href"])
            result = {"url": url, "title": title, "images": imgs[:4], "description": desc,
                      "pdf_urls": list(dict.fromkeys(pdfs))[:1]}
    except Exception as e:
        print(f"  teka fetch failed {code}: {e}", file=sys.stderr)
    cache[code] = result
    return result


def sql_str(s):
    return "'" + (s or "").replace("'", "''") + "'"


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    pending = load_picturless()
    ejim_rows = [r for r in pending if re.search(r"\bEJIM\b", (r["name"] or "").upper())]
    teka_rows = [r for r in pending if re.search(r"\bTEKA\b", (r["name"] or "").upper())]
    print(f"picturless EJIM: {len(ejim_rows)}, TEKA: {len(teka_rows)}")

    assignments = []
    stats = Counter()

    # EJIM name matching
    if ejim_rows:
        catalogue = crawl_ejim()
        postings = defaultdict(list)
        entries = []
        for p in catalogue:
            text_norm = expand_abbr(M.norm_text(p["name"]))
            toks = token_set_ejim(text_norm)
            entries.append({**p, "text_norm": text_norm, "tokens": toks, "sizes": size_tokens(text_norm)})
        for i, e in enumerate(entries):
            for tok in e["tokens"]:
                postings[tok].append(i)
        for row in ejim_rows:
            # exact EJIM reference in label wins
            chosen = None
            tier = "name"
            for tok in re.findall(r"[A-Za-z0-9]+", row["name"] or ""):
                if re.fullmatch(r"(JSB|JCU|JDI)\d+", tok.upper()):
                    hits = [e for e in entries if M.norm_key(e["ref"]) == M.norm_key(tok)]
                    if len(hits) == 1:
                        chosen, tier = hits[0], "code"
                    break
            if not chosen:
                label_clean = expand_abbr(clean_label(row["name"], {"ejim"}))
                lt = token_set_ejim(label_clean)
                lsizes = size_tokens(M.norm_text(row["name"] or ""))
                counter = Counter()
                for tok in lt:
                    for i in postings.get(tok, []):
                        counter[i] += 1
                scored = []
                for i, overlap in counter.items():
                    if overlap < 2 and overlap < len(lt):
                        continue
                    e = entries[i]
                    if lsizes and e["sizes"] and lsizes.isdisjoint(e["sizes"]):
                        continue  # size conflict: Ø33 label must not get the Ø40 picture
                    inter = len(lt & e["tokens"])
                    containment = inter / min(len(lt), len(e["tokens"])) if e["tokens"] else 0
                    jaccard = inter / len(lt | e["tokens"]) if e["tokens"] else 0
                    ratio = difflib.SequenceMatcher(None, label_clean, e["text_norm"]).ratio()
                    ok = containment >= 0.7 and jaccard >= 0.3 and (ratio >= 0.6 or containment >= 0.85)
                    scored.append((max(ratio, containment), ok, e))
                scored.sort(key=lambda x: -x[0])
                if scored and scored[0][1]:
                    # identical-name duplicates (same product via several
                    # categories) must not zero the margin: compare with
                    # the first candidate whose name actually differs.
                    second = next(
                        (s for s in scored[1:] if s[2]["text_norm"] != scored[0][2]["text_norm"]),
                        None,
                    )
                    if second is None or scored[0][0] - second[0] >= 0.05 or second[0] < 0.85:
                        chosen = scored[0][2]
            if not chosen:
                stats["EJIM:none"] += 1
                continue
            assignments.append({
                "slug": row["slug"], "ref": row["ref"], "name": row["name"],
                "had_description": bool((row.get("description") or "").strip()),
                "marque": "EJIM", "code": chosen["ref"], "source_name": chosen["name"],
                "tier": tier, "description": (chosen["description"] or "")[:20000],
                "attributes": {}, "image_urls": chosen["images"], "pdf_urls": [],
            })
            stats[f"EJIM:{tier}"] += 1

    # TEKA reference matching
    if teka_rows:
        cache = {}
        if os.path.isfile(TEKA_CACHE):
            cache = json.load(open(TEKA_CACHE, encoding="utf-8"))
        for row in teka_rows:
            codes = []
            for tok in re.findall(r"[A-Za-z0-9]+", row["name"] or ""):
                if len(tok) >= 7 and any(c.isdigit() for c in tok):
                    codes.append(tok)
            sup = (row.get("supplier_reference") or "").strip()
            if sup.upper().startswith("TEKA") and len(sup) > 4:
                codes.append(sup[4:].lstrip("-/ "))
            chosen, code_used = None, None
            for code in dict.fromkeys(codes):
                res = fetch_teka(code, cache)
                if res and res["images"]:
                    chosen, code_used = res, code
                    break
                time.sleep(DELAY)
            with open(TEKA_CACHE, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
            if not chosen:
                stats["TEKA:none"] += 1
                continue
            assignments.append({
                "slug": row["slug"], "ref": row["ref"], "name": row["name"],
                "had_description": bool((row.get("description") or "").strip()),
                "marque": "TEKA", "code": code_used, "source_name": chosen["title"],
                "tier": "code", "description": (chosen["description"] or "")[:20000],
                "attributes": {}, "image_urls": chosen["images"], "pdf_urls": chosen["pdf_urls"],
            })
            stats["TEKA:code"] += 1

    report = {
        "ejim_candidates": len(ejim_rows), "teka_candidates": len(teka_rows),
        "assigned": len(assignments),
        "description_filled": sum(1 for a in assignments if not a["had_description"] and a["description"].strip()),
        "with_fiche_pdf": sum(1 for a in assignments if a["pdf_urls"]),
        "stats": dict(stats), "apply": APPLY,
    }
    with open(os.path.join(OUT_DIR, "marques-assignments.json"), "w", encoding="utf-8") as f:
        json.dump(assignments, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "marques-report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    for a in assignments[:16]:
        print(f"  [{a['marque']}:{a['tier']}] {a['ref']} {a['name'][:55]!r} -> {a['source_name'][:55]!r} "
              f"code={a['code']} pdfs={len(a['pdf_urls'])} desc={len(a['description'])}")

    if not APPLY:
        print("dry-run only: pass --apply to download files and update DB")
        return 0

    lines = ["BEGIN;"]
    copied_img = copied_pdf = 0
    for a in assignments:
        slug = a["slug"]
        key = a["marque"].lower()
        dest_dir = os.path.join(BACKEND, "public", "uploads", "catalogue", key, slug)
        os.makedirs(dest_dir, exist_ok=True)
        urls = []
        for src in a["image_urls"]:
            fname = os.path.basename(src.split("?")[0])
            # keep original extension from URL path
            dst = os.path.join(dest_dir, fname)
            if not (os.path.isfile(dst) and os.path.getsize(dst) > 0):
                r = http_get(src if src.startswith("http") else "https://ejim.tn" + src, timeout=45)
                if r.status_code != 200 or len(r.content) == 0:
                    continue
                with open(dst, "wb") as fh:
                    fh.write(r.content)
                copied_img += 1
                time.sleep(DELAY)
            urls.append(f"/uploads/catalogue/{key}/{slug}/{fname}")
        if not urls:
            continue
        pdf_json = []
        for pdf in a["pdf_urls"]:
            fname = os.path.basename(pdf.split("?")[0]) or "fiche-technique.pdf"
            if "?" in fname or not fname.lower().endswith(".pdf"):
                fname = f"fiche-{a['code']}.pdf"
            dst = os.path.join(dest_dir, fname)
            pdf_url = pdf if pdf.startswith("http") else "https://strohm-teka.com" + (pdf if pdf.startswith("/") else "/" + pdf)
            if not (os.path.isfile(dst) and os.path.getsize(dst) > 0):
                try:
                    r = requests.get(pdf_url, headers={**UA, "Accept": "application/pdf"}, timeout=45)
                except requests.RequestException as e:
                    print(f"  fiche download skipped {pdf_url}: {e}", file=sys.stderr)
                    continue
                if r.status_code != 200 or not r.content.startswith(b"%PDF"):
                    print(f"  fiche download skipped (not a PDF, HTTP {r.status_code}) {pdf_url}", file=sys.stderr)
                    continue
                with open(dst, "wb") as fh:
                    fh.write(r.content)
                copied_pdf += 1
                time.sleep(DELAY)
            pdf_json.append({"name": "Fiche technique", "url": f"/uploads/catalogue/{key}/{slug}/{fname}", "type": "pdf"})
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
            f"'system:dolibarr-import', {sql_str('Picture+desc from ' + a['marque'] + ' code ' + str(a['code']) + ' ref ' + a['ref'])}, now());"
        )
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "marques-updates.sql"), "w", encoding="utf-8") as f:
        f.write(sql_text)
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app",
         "-v", "ON_ERROR_STOP=1", "-q"],
        cwd=BACKEND, input=sql_text.encode("utf-8"), capture_output=True, timeout=300,
    )
    if r.returncode != 0:
        print(r.stderr.decode("utf-8", "replace")[:2000], file=sys.stderr)
        raise SystemExit("DB update failed (files already copied are harmless, re-run is idempotent)")
    print(f"images downloaded: {copied_img}, PDFs downloaded: {copied_pdf}, DB updated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
