#!/usr/bin/env python3
"""Scrape Pimtas (pimtas.com EN catalogue) for pending Dolibarr-imported
products still without a picture.

Pimtas product pages are families: one photo set, a KOD/CODE table by
diameter, and a Data Sheet PDF. Matching is by translated family
keywords (FR label -> EN) plus a KOD row whose diameters intersect
the label diameters, unique family only. Dry-run by default
(cache: out/pimtas-products.json); --apply downloads images/PDFs into
public/uploads/catalogue/pimtas/<slug>/ and updates DB rows
fill-empty only (picture, downloads=Data Sheet, attributes/
characteristics from the matched KOD row), plus audit rows.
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
CACHE = os.path.join(OUT_DIR, "pimtas-products.json")
CATEGORIES = [
    "uh-pvc-fittings", "u-pvc-pipes", "pool-equipment", "compression-fittings",
    "hdpe", "pp", "clamps", "filter-systems", "drip-irrigation", "other-products",
]
MENU_ALTS = {
    "About Us", "News", "PVC", "Compression Fittings", "PP", "HDPE",
    "Drip Irrigation", "Clamps", "Plate and Solid Rod", "Pool Equipment",
    "Filter Systems", "Other Products",
}
FR_EN = {
    "coude": "elbow", "vanne": "valve", "bouchon": "cap", "manchon": "coupling",
    "reduction": "reducer", "reduct": "reducer", "embout": "adapter",
    "tube": "pipe", "raccord": "adapter", "bride": "flange", "collier": "clamp",
    "clapet": "check", "filtre": "filter", "pompe": "pump", "te": "tee",
    "union": "union", "prise": "outlet", "bague": "ring", "joint": "gasket",
}
STRONG = {"elbow", "cap", "coupling", "reducer", "adapter", "tee", "flange",
          "valve", "pipe", "clamp", "filter", "pump", "union", "nipple",
          "sleeve", "bushing", "plug", "gasket", "ring", "outlet"}
PIMTAS_SIZES = {"16", "20", "25", "32", "40", "50", "63", "75", "90", "110",
                "125", "140", "160", "200", "225", "250", "280", "315", "355", "400"}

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
        " AND name ILIKE '%PIMTAS%' ORDER BY ref) t;"
    )
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app", "-At", "-c", sql],
        cwd=BACKEND, capture_output=True, text=True, timeout=120,
    )
    if r.returncode != 0:
        print(r.stderr, file=sys.stderr)
        raise SystemExit("could not export pending products from DB")
    return json.loads(r.stdout.strip() or "[]")


def parse_product(url):
    r = http_get(url, timeout=45)
    if r.status_code != 200:
        return None
    s = BeautifulSoup(r.text, "html.parser")
    h1 = s.find("h1")
    name = h1.get_text(" ", strip=True) if h1 else ""
    imgs = []
    for im in s.find_all("img"):
        src = im.get("data-src") or im.get("src") or ""
        if "wp-content/uploads" in src and "favicon" not in src \
                and (im.get("alt") or "") not in MENU_ALTS and src not in imgs:
            imgs.append(src)
    rows = []
    for tb in s.find_all("table"):
        headers = [c.get_text(" ", strip=True).upper() for c in tb.find_all(["th", "td"])[:8]]
        if not any("KOD" in h or "CODE" in h for h in headers):
            continue
        for tr in tb.find_all("tr")[1:]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            if len(cells) < 3:
                continue
            dias = set(re.findall(r"\d{2,4}", " ".join(cells[:2])))
            code = next((c for c in cells if re.fullmatch(r"\d{7,10}", c)), "")
            rows.append({"cells": cells, "diameters": sorted(dias), "code": code})
        break
    pdfs = [a["href"] for a in s.find_all("a", href=True) if ".pdf" in a["href"]]
    return {"url": url, "name": name, "images": imgs[:4], "kod_rows": rows,
            "pdf_urls": list(dict.fromkeys(pdfs))[:1]}


def crawl_pimtas():
    if os.path.isfile(CACHE) and "--refresh" not in sys.argv:
        data = json.load(open(CACHE, encoding="utf-8"))
        print(f"cached Pimtas: {len(data)} products", flush=True)
        return data
    urls, seen = [], set()
    for cat in CATEGORIES:
        page = 1
        while page <= 10:
            url = f"https://pimtas.com/en/product-category/{cat}/" + ("" if page == 1 else f"?page={page}")
            try:
                r = http_get(url, timeout=45)
            except Exception as e:
                print(f"  pimtas listing failed {url}: {e}", file=sys.stderr, flush=True)
                break
            found = sorted(set(re.findall(r'href="(https://pimtas\.com/en/product/[^"]+)"', r.text)))
            new = [u for u in found if u not in seen]
            if not new:
                break
            for u in new:
                seen.add(u)
                urls.append(u)
            page += 1
            time.sleep(DELAY)
    print(f"Pimtas product urls: {len(urls)}", flush=True)
    products = []
    for i, u in enumerate(urls):
        try:
            p = parse_product(u)
        except Exception as e:
            print(f"  pimtas product failed {u}: {e}", file=sys.stderr, flush=True)
            p = None
        if p and p["name"] and p["images"]:
            products.append(p)
        if (i + 1) % 25 == 0:
            print(f"  pimtas {i + 1}/{len(urls)}", flush=True)
            os.makedirs(OUT_DIR, exist_ok=True)
            with open(CACHE, "w", encoding="utf-8") as f:
                json.dump(products, f, ensure_ascii=False)
        time.sleep(DELAY)
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False)
    print(f"Pimtas catalogue: {len(products)} products with images", flush=True)
    return products


def analyze_label(name):
    """Extract diameters / elbow angle / PN / connection from a FR label."""
    raw = (name or "").upper()
    ln = M.norm_text(name)
    pn_m = re.search(r"\bPN\s?(\d+)\b", raw)
    pn = pn_m.group(1) if pn_m else None
    nums = [n for n in re.findall(r"\d{2,4}", re.sub(r"PN\s?\d+", " ", raw)) if n in PIMTAS_SIZES]
    angle = None
    diameters = set(nums)
    if "coude" in ln and len(nums) >= 2 and nums[1] in {"90", "45", "60", "30", "11", "22"}:
        angle = nums[1]
        diameters = {nums[0]}
    conn = None
    if "pression" in ln or re.search(r"\bac\b", ln) or "coller" in ln:
        conn = "solvent"
    elif "filete" in ln or "visser" in ln or "visse" in ln:
        conn = "threaded"
    return {"diameters": diameters, "angle": angle, "pn": pn, "conn": conn, "ln": ln}


def family_requirements(ln):
    """FR label type -> acceptable EN name-token sets (any-of per type)."""
    reqs = []
    padded = f" {ln} "
    if "spherique" in ln or ("vanne" in ln and ("pression" in ln or "coller" in ln)):
        reqs.append({"ball"})
        reqs.append({"valve"})
    if "union" in ln:
        reqs.append({"union"})
    if "coude" in ln:
        reqs.append({"elbow", "bend"})
    if "bouchon" in ln:
        reqs.append({"cap", "plug"})
    if "manchon" in ln:
        reqs.append({"coupling", "sleeve", "union"})
    if "reduction" in ln or "reduct" in ln:
        reqs.append({"reducer", "reducing"})
    if "embout" in ln or "raccord" in ln:
        reqs.append({"adapter", "union"})
    if " te " in padded:
        reqs.append({"tee"})
    if "bride" in ln:
        reqs.append({"flange"})
    if "collier" in ln:
        reqs.append({"clamp", "collar"})
    if "clapet" in ln:
        reqs.append({"check"})
    if "tube" in ln:
        reqs.append({"pipe"})
    if "vanne" in ln and not reqs:
        reqs.append({"valve"})
    return reqs


def sql_str(s):
    return "'" + (s or "").replace("'", "''") + "'"


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    pending = load_picturless()
    print(f"picturless PIMTAS: {len(pending)}", flush=True)
    catalogue = crawl_pimtas() if pending else []
    for p in catalogue:
        p["name_tokens"] = set(M.norm_text(p["name"]).split())

    assignments, stats = [], Counter()
    for row in pending:
        ana = analyze_label(row["name"])
        ln, dias = ana["ln"], ana["diameters"]
        reqs = family_requirements(ln)
        cands = []
        for p in catalogue:
            ntoks = p["name_tokens"]
            if reqs and not all(req & ntoks for req in reqs):
                continue
            # bare REDUCTION (no TE/COUDE/… in label) is a reducing bush/coupling,
            # never a tee/elbow/valve: reject those families outright
            if "reduction" in ln and not any(k in ln for k in ("te ", "coude", "manchon", "vanne", "bouchon", "embout")) \
                    and ({"tee", "elbow", "bend", "valve", "cap"} & ntoks):
                continue
            if ana["angle"] and ana["angle"] not in ntoks:
                continue
            if ana["pn"] and "pn" in p["name"].lower() and f"pn{ana['pn']}" not in M.norm_text(p["name"]).replace(" ", ""):
                continue
            if "mal" in ln.split() and "male" not in ntoks and reqs:
                pass  # male/female discrimination handled by preference below, not a hard filter
            row_match = None
            if dias and p["kod_rows"]:
                exact = [r for r in p["kod_rows"] if dias <= set(r["diameters"])]
                if not exact:
                    continue
                row_match = exact[0]
            cands.append((p, row_match))
        if len(cands) > 1 and ana["conn"] == "solvent":
            sol = [(p, r) for p, r in cands if "solvent" in p["name_tokens"]]
            if sol:
                cands = sol
        if len(cands) > 1 and ana["conn"] == "threaded":
            thr = [(p, r) for p, r in cands if "solvent" not in p["name_tokens"]]
            if thr:
                cands = thr
        if len(cands) > 1 and "male" in ln.split():
            male = [(p, r) for p, r in cands if "male" in p["name_tokens"]]
            if male:
                cands = male
        if len(cands) > 1 and "femelle" in ln.split():
            fem = [(p, r) for p, r in cands if "female" in p["name_tokens"]]
            if fem:
                cands = fem
        if len(cands) != 1:
            stats["none" if not cands else "ambiguous"] += 1
            continue
        p, krow = cands[0]
        attrs = {}
        if krow:
            attrs = {"DIA": " / ".join(krow["cells"][:2]), "CODE": krow["code"]}
            if len(krow["cells"]) > 3:
                attrs["L (MM)"] = krow["cells"][3]
        assignments.append({
            "slug": row["slug"], "ref": row["ref"], "name": row["name"],
            "had_description": bool((row.get("description") or "").strip()),
            "marque": "PIMTAS", "code": (krow or {}).get("code", ""), "source_name": p["name"],
            "tier": "family_diameter", "description": "",
            "attributes": attrs, "image_urls": p["images"], "pdf_urls": p["pdf_urls"],
        })
        stats["family_diameter"] += 1

    report = {
        "pimtas_candidates": len(pending), "assigned": len(assignments),
        "with_fiche_pdf": sum(1 for a in assignments if a["pdf_urls"]),
        "stats": dict(stats), "apply": APPLY,
    }
    with open(os.path.join(OUT_DIR, "pimtas-assignments.json"), "w", encoding="utf-8") as f:
        json.dump(assignments, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "pimtas-report.json"), "w", encoding="utf-8") as f:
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
        dest_dir = os.path.join(BACKEND, "public", "uploads", "catalogue", "pimtas", slug)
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
            urls.append(f"/uploads/catalogue/pimtas/{slug}/{fname}")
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
            pdf_json.append({"name": "Fiche technique", "url": f"/uploads/catalogue/pimtas/{slug}/{fname}", "type": "pdf"})
        chars = [{"label": str(k), "value": str(v)[:255]} for k, v in (a["attributes"] or {}).items()]
        lines.append(
            "UPDATE storefront_product_view SET "
            f"image_path={sql_str(urls[0])}, "
            f"images={sql_str(json.dumps(urls, ensure_ascii=False))}::json, "
            f"additional_images={sql_str(json.dumps(urls[1:], ensure_ascii=False))}::json, "
            f"downloads=CASE WHEN downloads::text='[]' AND {sql_str(json.dumps(pdf_json))}::text<>'[]' THEN {sql_str(json.dumps(pdf_json, ensure_ascii=False))}::json ELSE downloads END, "
            f"brand=CASE WHEN brand='' THEN 'PIMTAS' ELSE brand END, "
            f"attributes=CASE WHEN attributes::text='{{}}' THEN {sql_str(json.dumps(a['attributes'] or {}, ensure_ascii=False))}::json ELSE attributes END, "
            f"characteristics=CASE WHEN characteristics::text='[]' THEN {sql_str(json.dumps(chars, ensure_ascii=False))}::json ELSE characteristics END "
            f"WHERE slug={sql_str(slug)} AND image_path='';"
        )
        lines.append(
            "INSERT INTO catalog_audit_log (id, action, target_type, target_slug, actor_id, reason, created_at) "
            f"VALUES (gen_random_uuid(), 'DOLIBARR_PICTURE_ASSIGNED', 'product', {sql_str(slug)}, "
            f"'system:dolibarr-import', {sql_str('Picture+fiche from PIMTAS family ' + a['source_name'][:60] + ' ref ' + a['ref'])}, now());"
        )
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "pimtas-updates.sql"), "w", encoding="utf-8") as f:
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
