#!/usr/bin/env python3
"""Apply strict matches from WooCommerce Store API catalogues
(cbmtunisie.com.tn -> CBM, distribution.abidmed.com -> ABID MED)
to pending Dolibarr-imported products still without a picture.

Matching is deliberately conservative:
  * CBM: exact compact product code (name or SKU) equal to the label's
    supplier reference or a code token in the label.  If the API has
    several entries for the same code, they must share the same main
    image; the gallery of the richest entry is used.  Label/slug key
    attributes (bowls, shape, colour) must not conflict.
  * ABID MED: only COBSA mosaic variants.  The API variant code (e.g.
    3003) must appear as a standalone token in a mosaic label and the
    colour in the label must match the variant colour; labels naming a
    different collection (IRIS, FOG MIX, ...) are rejected.

Dry-run by default; --apply downloads images into
public/uploads/catalogue/<source>/<slug>/ and updates DB rows
fill-empty only, plus one audit row per product.  Idempotent.
"""
import html
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from collections import Counter, defaultdict

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(BASE, "..", ".."))
OUT_DIR = os.path.join(BASE, "out")
APPLY = "--apply" in sys.argv
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/152.0.0.0 Safari/537.36"}
DELAY = 0.1

_spec = importlib.util.spec_from_file_location("dolibarr_match", os.path.join(BASE, "match.py"))
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


def http_get(url, timeout=45, accept="image/*,*/*;q=0.8"):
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


def fold(s):
    s = unicodedata.normalize("NFD", s or "").encode("ascii", "ignore").decode()
    return s.upper()


def compact(s):
    return re.sub(r"[^A-Z0-9]+", "", fold(s))


def words_norm(s):
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", fold(s)).split())


def code_tokens(s):
    return [compact(t) for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9/.\-]*", s or "")]


def plain_text(raw):
    txt = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw or "")
    txt = re.sub(r"(?s)<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    txt = txt.replace("\xa0", " ")
    txt = re.sub(r"(?i)\b(?:Add to|Remove from)\s+Wishlist\b", " ", txt)
    lines = []
    for line in txt.splitlines():
        line = " ".join(line.split())
        if not line:
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def product_description(p):
    for key in ("description", "short_description"):
        txt = plain_text(p.get(key) or "")
        if txt:
            return txt[:6000]
    return ""


# ---------------------------------------------------------------------------
# CBM matching
# ---------------------------------------------------------------------------

CBM_COLOR_TERMS = {
    "blanc", "blanche", "lait", "noir", "noire", "matt", "mat", "gris", "grise",
    "titanium", "aluminium", "sahara", "marron", "argan", "truffe", "argent",
    "chrome", "dore", "doree", "bronze", "cuivre", "rouge", "tuscany", "toscane",
    "anthracite", "beige", "ivoire", "nacre", "bleu", "vert", "or", "rose",
}
CBM_CONFLICT_GROUPS = [
    ("blanc", "blanche", "lait"), ("noir", "noire"), ("gris", "grise", "titanium", "aluminium"),
    ("marron", "argan", "truffe", "sable", "sahara", "beige"),
    ("bronze", "cuivre", "dore", "or"), ("rouge", "tuscany", "toscane"),
]


def attribute_conflicts(label_text, target_text):
    """Return list of conflicting attribute evidence between label and API
    product (slug + name + attributes).  Only checks features that are
    explicitly stated on both sides."""
    lt, tt = words_norm(label_text), words_norm(target_text)
    lw, tw = set(lt.split()), set(tt.split())
    conflicts = []
    # number of bowls ("1 BAC" / "2 BAC" / "1 bac" etc.)
    def bowls(text):
        found = set()
        for m in re.finditer(r"\b([12])\s*(?:BAC|CUVE|BASSIN)S?\b", text):
            found.add(m.group(1))
        for m in re.finditer(r"\b(?:1|UNE?)\s*BAC\b", text):
            found.add("1")
        return found
    lb = {re.sub(r"\D", "", x) for x in re.findall(r"\b([12])\s*BACS?\b", words_norm(label_text))}
    tb = {re.sub(r"\D", "", x) for x in re.findall(r"\b([12])\s*BACS?\b", words_norm(target_text))}
    # slugs encode '1-bac' / '2-bac' / '1-bacs' etc.
    tb |= {m for m in re.findall(r"\b([12])[- ]BAS?C?S?\b", " ".join(target_text.lower().split())) if False}
    if lb and tb and lb.isdisjoint(tb):
        conflicts.append(f"bowls {sorted(lb)} vs {sorted(tb)}")
    # round vs square
    for a, b in (("rond", "carre"), ("carre", "rond"), ("round", "square"), ("square", "round")):
        if a in lw and b in tw:
            conflicts.append(f"shape {a} vs {b}")
    # dimensions: any explicit 'diam 435'/'435' vs slug dimension
    ladim = set(re.findall(r"(?:diam(?:etre)?\.?|d)\s*(\d{2,3})\b", lt))
    lxd = set(re.findall(r"\b(\d{2,4})\s*[*x]\s*(\d{2,4})\b", lt))
    tdim = set(re.findall(r"\b(\d{2,4})\s*[*x]\s*(\d{2,4})\b", tt))
    if lxd and tdim and lxd.isdisjoint(tdim):
        conflicts.append(f"dims {sorted(lxd)} vs {sorted(tdim)}")
    # explicit colour words
    lcol = {w for w in lw if w in CBM_COLOR_TERMS}
    tcol = {w for w in tw if w in CBM_COLOR_TERMS}
    # normalize synonyms
    def canon(cols):
        out = set()
        for c in cols:
            if c in {"lait", "blanche"}: out.add("blanc")
            elif c == "blanche": out.add("blanc")
            elif c == "noire": out.add("noir")
            elif c == "grise": out.add("gris")
            elif c in {"titanium"}: out.add("gris")
            elif c in {"toscane"}: out.add("rouge")
            elif c in {"doree"}: out.add("dore")
            elif c in {"truffe", "sable", "sahara", "beige"}: out.add("marron")
            elif c in {"mat", "matt"}: continue
            else: out.add(c)
        return out
    lc, tc = canon(lcol), canon(tcol)
    if lc and tc and lc.isdisjoint(tc):
        conflicts.append(f"colour {sorted(lc)} vs {sorted(tc)}")
    return conflicts


def build_cbm(cbm):
    idx = defaultdict(list)
    for p in cbm:
        if not (p.get("images") or []):
            continue
        name = (p.get("name") or "").strip()
        keys = set()
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9/.\- ]{2,}", name) and any(c.isdigit() for c in name) and any(c.isalpha() for c in name):
            keys.add(compact(name))
        if p.get("sku"):
            keys.add(compact(p["sku"]))
        for k in keys:
            if len(k) >= 4 and not k.isdigit():
                idx[k].append(p)
    assignments, rejected = [], []
    for row in load_picturless():
        label = row["name"] or ""
        cands = set()
        sr = compact(row.get("supplier_reference") or "")
        if len(sr) >= 4 and not sr.isdigit() and sr in idx:
            cands.add(sr)
        for t in code_tokens(label):
            if len(t) >= 4 and not t.isdigit() and any(c.isdigit() for c in t) and any(c.isalpha() for c in t) and t in idx:
                cands.add(t)
        for c in sorted(cands):
            ps = idx[c]
            # multiple entries with same code: require identical main image URL
            mains = {p["images"][0]["src"].split("?")[0] for p in ps}
            if len(mains) > 1:
                rejected.append({"ref": row["ref"], "name": label, "code": c, "reason": "code maps to different images"})
                continue
            best = max(ps, key=lambda p: len(p["images"]))
            meta = best.get("slug", "") + " " + (best.get("name") or "") + " " + " ".join(
                t.get("name", "") for a in (best.get("attributes") or []) for t in (a.get("terms") or [])
            )
            conflicts = attribute_conflicts(label, meta.replace("-", " "))
            if conflicts:
                rejected.append({"ref": row["ref"], "name": label, "code": c, "reason": "; ".join(conflicts)})
                continue
            images = []
            for im in best["images"]:
                src = im["src"]
                if src not in images:
                    images.append(src)
            assignments.append({
                "source": "cbm", "slug": row["slug"], "ref": row["ref"], "name": label,
                "had_description": bool((row.get("description") or "").strip()),
                "code": best.get("name", "").strip(), "source_name": best.get("name", "").strip(),
                "source_slug": best.get("slug", ""),
                "description": product_description(best),
                "image_urls": images,
            })
    return assignments, rejected


# ---------------------------------------------------------------------------
# ABID MED matching: COBSA mosaics only
# ---------------------------------------------------------------------------

ABID_MOSAIC_COLORS = {
    "AZUL CLARO": {"BLEU"},
    "ESTELA": {"VERT"},
    "PAPUA BLEU": {"BLEU"},
    "BORNEO": {"VERT", "BLEU"},
    "MANHATTAN": {"NOIR", "GRIS"},
    "PLATINO": {"BLANC"},
    "CRETA": {"BLANC", "BEIGE", "GRIS"},
    "JAEN": {"MARRON", "BEIGE", "VERT"},
    "DARK": {"NOIR", "GRIS"},
    "MEDIUM": {"GRIS", "VERT", "BLEU"},
    "SAPHIRE": {"BLEU", "VERT"},
}
ABID_COLLECTION_CONFLICTS = {"IRIS", "FOG", "BALI", "PIERRE"}


def build_abid(abid):
    assignments, rejected = [], []
    rows = load_picturless()
    mosaic_products = []
    for p in abid:
        if not (p.get("images") or []):
            continue
        cats = " ".join(c.get("name", "") for c in (p.get("categories") or []))
        if "MOSA" not in fold(cats) and "MOSA" not in fold(p.get("name")):
            continue
        m = re.fullmatch(r"([A-Za-zÉÈÀÂÎÔÛÜÇ' ]+?)\s+(\d{3,4})", (p.get("name") or "").strip())
        if not m:
            continue
        mosaic_products.append((m.group(1).strip().upper(), m.group(2), p))
    used = set()
    for row in rows:
        label = row["name"] or ""
        if "MOSAIQUE" not in fold(label) and "MOSA" not in fold(label):
            continue
        toks = set(re.findall(r"\b\d{3,4}\b", label))
        for variant_name, code, p in mosaic_products:
            if code not in toks:
                continue
            lw = set(words_norm(label).split())
            conflicts = []
            if lw & {c for c in ABID_COLLECTION_CONFLICTS}:
                conflicts.append("different collection named in label")
            expected = ABID_MOSAIC_COLORS.get(variant_name)
            if expected and not (lw & expected):
                conflicts.append(f"label colour does not match {variant_name}")
            if conflicts:
                rejected.append({"ref": row["ref"], "name": label, "code": code,
                                 "variant": variant_name, "reason": "; ".join(conflicts)})
                continue
            key = (row["slug"], p["id"])
            if key in used:
                continue
            used.add(key)
            assignments.append({
                "source": "abidmed", "slug": row["slug"], "ref": row["ref"], "name": label,
                "had_description": bool((row.get("description") or "").strip()),
                "code": code, "source_name": p["name"],
                "source_slug": p.get("slug", ""),
                "description": product_description(p),
                "image_urls": [im["src"] for im in p["images"]],
            })
            break  # code is unique in label
    return assignments, rejected


def sql_str(s):
    return "'" + (s or "").replace("'", "''") + "'"


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    cbm = json.load(open(os.path.join(OUT_DIR, "cbm-api-products.json"), encoding="utf-8"))
    abid = json.load(open(os.path.join(OUT_DIR, "abidmed-products.json"), encoding="utf-8"))
    cbm_assign, cbm_rej = build_cbm(cbm)
    abid_assign, abid_rej = build_abid(abid)
    assignments = cbm_assign + abid_assign
    report = {
        "cbm_catalogue": len(cbm), "abidmed_catalogue": len(abid),
        "cbm_assigned": len(cbm_assign), "abidmed_assigned": len(abid_assign),
        "assigned": len(assignments),
        "description_filled": sum(1 for a in assignments if not a["had_description"] and a["description"]),
        "cbm_rejected": cbm_rej, "abidmed_rejected": abid_rej,
        "apply": APPLY,
    }
    with open(os.path.join(OUT_DIR, "woo-api-assignments.json"), "w", encoding="utf-8") as f:
        json.dump(assignments, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "woo-api-report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in report.items() if not k.endswith("_rejected")}, ensure_ascii=False, indent=2))
    for a in assignments:
        print(f"  {a['source']:7} {a['ref']} {a['name'][:62]!r} -> {a['source_name'][:40]!r} [{a['code']}] imgs={len(a['image_urls'])} desc={len(a['description'])}")
    for r in cbm_rej + abid_rej:
        print("  REJECT", r)

    if not APPLY:
        print("dry-run only: pass --apply to download files and update DB")
        return 0

    lines = ["BEGIN;"]
    copied = 0
    for a in assignments:
        slug, source = a["slug"], a["source"]
        dest_dir = os.path.join(BACKEND, "public", "uploads", "catalogue", source, slug)
        os.makedirs(dest_dir, exist_ok=True)
        urls = []
        for src in a["image_urls"]:
            base = os.path.basename(src.split("?")[0])
            base = re.sub(r"[^A-Za-z0-9._-]+", "_", base) or "image.jpg"
            if "." not in base:
                base += ".jpg"
            dst = os.path.join(dest_dir, base)
            if not (os.path.isfile(dst) and os.path.getsize(dst) > 0):
                try:
                    r = http_get(src, timeout=45)
                except Exception as e:
                    print(f"  image skipped {src}: {e}", file=sys.stderr)
                    continue
                if r.status_code != 200 or len(r.content) < 200:
                    print(f"  image skipped {src}: HTTP {r.status_code}", file=sys.stderr)
                    continue
                with open(dst, "wb") as fh:
                    fh.write(r.content)
                copied += 1
                time.sleep(DELAY)
            urls.append(f"/uploads/catalogue/{source}/{slug}/{base}")
            if len(urls) >= 4:
                break
        if not urls:
            continue
        desc = a["description"].replace("\r", "")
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
            f"'system:dolibarr-import', {sql_str('Picture+desc from ' + source.upper() + ' ' + a['source_name'][:60] + ' ref ' + a['code'])}, now());"
        )
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "woo-api-updates.sql"), "w", encoding="utf-8") as f:
        f.write(sql_text)
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app", "-v", "ON_ERROR_STOP=1", "-q"],
        cwd=BACKEND, input=sql_text.encode("utf-8"), capture_output=True, timeout=300,
    )
    if r.returncode != 0:
        print(r.stderr.decode("utf-8", "replace")[:2000], file=sys.stderr)
        raise SystemExit("DB update failed (files already copied are harmless, re-run is idempotent)")
    print(f"images downloaded: {copied}, DB updated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
