#!/usr/bin/env python3
"""Find pictures for pending Dolibarr-imported products that have none.

Searches the supplier scrape folders in ../nobili-scrapping
(sopal / cbm / nobili / sanindusa catalogues) beyond the code-in-label
matching of match.py, in this order:

  1. code_concat   supplier code in the label, allowing the code to be
                   split by separators/spaces (adjacent-token joins)
  2. ref_fourn     Dolibarr fournisseur price reference lookup
  3. ean           real EAN (barcode) against folder variant EANs
  4. name_fuzzy    conservative name/description fuzzy match
                   (unique best candidate above a high threshold)

Products with no confident match are skipped (no picture assigned).
Dry-run by default: writes out/picture-assignments.json +
out/picture-report.json and prints counts/samples, copies nothing.
With --apply: copies images into public/uploads/catalogue/<supplier>/
<slug>/ and updates the DB rows (image_path/images/additional_images,
description/technical_info/attributes/colors/characteristics and
brand/supplier_reference only fill-empty), plus one audit row each.
Idempotent: only products still missing a picture are considered.
"""
import difflib
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(BASE, "..", ".."))
OUT_DIR = os.path.join(BASE, "out")
APPLY = "--apply" in sys.argv

_spec = importlib.util.spec_from_file_location("dolibarr_match", os.path.join(BASE, "match.py"))
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

DUMP_PATH = os.environ.get(
    "DOLIBARR_SQL",
    "/home/yassine/Downloads/mysqldump_zidane_energie_16.0.1_202612151419 (2).sql",
)
STOPWORDS = {
    "avec", "pour", "des", "les", "une", "aux", "sur", "par", "plus",
    "the", "with", "and", "for",
}
BRAND_WORDS = ["sopal", "nobili", "sanindusa", "cbm", "associat", "bagno"]
SUPPLIER_PRIORITY = ["SOPAL", "CBM", "NOBILI", "SANINDUSA"]


def load_pending_without_picture():
    sql = (
        "SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM ("
        "SELECT slug, ref, name, brand, supplier_reference, ean, description,"
        " technical_info, attributes, colors, characteristics"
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


def load_ref_fourn():
    dump = M.Dump(DUMP_PATH)
    by_ref = {}
    ref_by_rowid = {}
    for p in dump.rows("llx_product"):
        ref_by_rowid[int(p["rowid"])] = (p["ref"] or "").strip()
    for r in dump.rows("llx_product_fournisseur_price"):
        ref = ref_by_rowid.get(int(r["fk_product"] or 0))
        rf = (r.get("ref_fourn") or "").strip()
        if ref and rf:
            by_ref.setdefault(ref, []).append(rf)
    print(f"fournisseur refs for {len(by_ref)} dump refs")
    return by_ref


def dedupe_entries(index, ean_index):
    seen, out = set(), []
    for entries in list(index.values()) + list(ean_index.values()):
        for e in entries:
            key = (e["supplier"], e["folder"], e["code"])
            if key in seen:
                continue
            seen.add(key)
            if e["images_abs"]:
                out.append(e)
    # one representative per (supplier, folder)
    by_folder = {}
    for e in out:
        by_folder.setdefault((e["supplier"], e["folder"]), e)
    return list(by_folder.values())


def entry_text(e):
    if e["supplier"] == "SOPAL":
        return e["name"]
    return f"{e['name']} {e['description'][:220]} {e.get('raw_category') or ''}"


def clean_label(label):
    """Label without supplier-code tokens and brand words, normalized."""
    toks = []
    for tok in M.norm_text(label).split():
        if tok in BRAND_WORDS:
            continue
        if len(tok) >= 4 and any(c.isdigit() for c in tok) and any(c.isalpha() for c in tok) \
                and not re.search(r"\d+(mm|cm|m|kw|w|v|hz|btu)$", tok):
            continue  # embedded supplier code, not part of the product name
        toks.append(tok)
    return " ".join(toks)


def token_set(text_norm):
    return {t for t in text_norm.split() if len(t) >= 4 and t not in STOPWORDS}


class FuzzyIndex:
    def __init__(self, entries):
        self.entries = entries
        self.texts = []
        self.tokens = []
        self.postings = defaultdict(list)
        for i, e in enumerate(entries):
            t = M.norm_text(entry_text(e))
            self.texts.append(t)
            ts = token_set(t)
            self.tokens.append(ts)
            for tok in ts:
                self.postings[tok].append(i)

    def candidates(self, label_clean):
        lt = token_set(label_clean)
        counter = Counter()
        for tok in lt:
            for i in self.postings.get(tok, []):
                counter[i] += 1
        return lt, [i for i, c in counter.items() if c >= 2 or c == len(lt)]


def score_candidate(label_clean, label_tokens, text_norm, entry_tokens):
    if not entry_tokens or not label_tokens:
        return 0.0, 0.0, 0.0
    inter = len(label_tokens & entry_tokens)
    containment = inter / min(len(label_tokens), len(entry_tokens))
    jaccard = inter / len(label_tokens | entry_tokens)
    ratio = difflib.SequenceMatcher(None, label_clean, text_norm).ratio()
    return containment, jaccard, ratio


KNOWN_BRANDS = {
    "SOPAL": "SOPAL", "EJIM": "EJIM", "NOBILI": "NOBILI", "NOBILIS": "NOBILI",
    "SANINDUSA": "SANINDUSA", "CBM": "CBM", "JIKA": "JIKA", "FERPLAST": "FERPLAST",
    "GROHE": "GROHE", "DURAVIT": "DURAVIT", "IDEVIT": "IDEVIT", "KLUDI": "KLUDI",
    "PAFFONI": "PAFFONI", "KARIBA": "KARIBA", "BAGNO": "BAGNO", "NDW": "NDW", "CGS": "CGS",
}


def valid_code_key(key):
    """Real supplier codes contain a digit; numeric-only codes need >= 8
    digits (Sanindusa variant refs), rejecting dimension concatenations
    like 200*200 -> 200200 and pure-alpha strings like color names."""
    if len(key) < 5 or not any(c.isdigit() for c in key):
        return False
    if any(c.isalpha() for c in key):
        return True
    return len(key) >= 8


def find_assignment(row, index, ean_index, fuzzy, ref_fourn):
    label = row["name"] or ""
    # Tier 1: code lookup with adjacent-token concatenation
    seqs = [s for s in re.findall(r"[A-Za-z0-9]+", label) if len(s) >= 2]
    hits = []
    seen = set()
    for i in range(len(seqs)):
        for span in (1, 2, 3):
            if i + span > len(seqs):
                break
            key = M.norm_key("".join(seqs[i:i + span]))
            if not valid_code_key(key):
                continue
            for k in {key, key.lstrip("0")}:
                for e in index.get(k, []):
                    if e["images_abs"] and id(e) not in seen:
                        seen.add(id(e))
                        hits.append(e)
    # Tier 2: fournisseur reference lookup
    if not hits:
        for rf in ref_fourn.get(row["ref"], []):
            if not any(c.isalpha() for c in rf):
                continue  # numeric fournisseur refs are internal sequential numbers, not catalogue codes
            for k in {M.norm_key(rf), M.norm_key(rf).lstrip("0")}:
                if not valid_code_key(k):
                    continue
                for e in index.get(k, []):
                    if e["images_abs"] and id(e) not in seen:
                        seen.add(id(e))
                        hits.append(e)
        tier = "ref_fourn"
    else:
        tier = "code_concat"
    # Tier 3: EAN
    if not hits and row.get("ean"):
        for e in ean_index.get(re.sub(r"\D", "", row["ean"]), []):
            if e["images_abs"] and id(e) not in seen:
                seen.add(id(e))
                hits.append(e)
        tier = "ean"
    if hits:
        hits.sort(key=lambda e: (SUPPLIER_PRIORITY.index(e["supplier"]), e["folder"]))
        top_supplier = hits[0]["supplier"]
        distinct_folders = {e["folder"] for e in hits if e["supplier"] == top_supplier}
        if len(distinct_folders) == 1:
            return hits[0], tier, 1.0
        hits = []  # ambiguous within the winning supplier: fall through to fuzzy
    # Tier 4: fuzzy name/description
    label_clean = clean_label(label)
    if len(label_clean) < 8:
        return None, "none", 0.0
    lt, cand_ids = fuzzy.candidates(label_clean)
    # Fuzzy matches are only trusted when the label itself names the
    # folder's marque (e.g. SOPAL products): a same-type picture of a
    # different brand (GEBERIT/TEKA/SASSI -> SOPAL folder) is a wrong
    # picture, and the instruction is to skip when not found.
    supplier_aliases = {
        "SOPAL": {"SOPAL", "SOP"}, "NOBILI": {"NOBILI", "NOBILIS"},
        "SANINDUSA": {"SANINDUSA"}, "CBM": {"CBM"},
    }
    label_words = set(re.findall(r"[A-Z]+", label.upper()))
    scored = []
    for i in cand_ids:
        e = fuzzy.entries[i]
        if not (supplier_aliases.get(e["supplier"], set()) & label_words):
            continue
        containment, jaccard, ratio = score_candidate(label_clean, lt, fuzzy.texts[i], fuzzy.tokens[i])
        if e["supplier"] == "SOPAL":
            score = max(ratio, containment)
            ok = containment >= 0.85 and jaccard >= 0.45
        else:
            score = ratio
            ok = ratio >= 0.92 and containment >= 0.6
        scored.append((score, ok, e))
    scored.sort(key=lambda x: -x[0])
    if scored and scored[0][1]:
        if len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.05 or scored[1][0] < 0.85:
            return scored[0][2], "name_fuzzy", round(scored[0][0], 3)
    return None, "none", 0.0


def sql_str(s):
    return "'" + (s or "").replace("'", "''") + "'"


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    pending = load_pending_without_picture()
    print(f"pending without picture: {len(pending)}")
    if not pending:
        print("nothing to do")
        return 0
    index, ean_index = M.build_code_index()
    entries = dedupe_entries(index, ean_index)
    print(f"folder entries with images (deduped by folder): {len(entries)}")
    fuzzy = FuzzyIndex(entries)
    ref_fourn = load_ref_fourn()

    assignments = []
    tier_stats = Counter()
    for row in pending:
        entry, tier, score = find_assignment(row, index, ean_index, fuzzy, ref_fourn)
        if not entry:
            tier_stats["none"] += 1
            continue
        # dedupe image files by basename, cap per supplier (match.py caps already)
        srcs, seen_base = [], set()
        for src in entry["images_abs"]:
            b = os.path.basename(src)
            if b not in seen_base:
                seen_base.add(b)
                srcs.append(src)
        slug = row["slug"]
        dest_dir = os.path.join(BACKEND, "public", "uploads", "catalogue",
                                M.UPLOAD_KEY[entry["supplier"]].lower(), slug)
        dest_urls = [f"/uploads/catalogue/{M.UPLOAD_KEY[entry['supplier']].lower()}/{slug}/{os.path.basename(s)}"
                     for s in srcs]
        dest_files = [os.path.join(dest_dir, os.path.basename(s)) for s in srcs]
        desc = entry["description"] or ""
        assignments.append({
            "slug": slug, "ref": row["ref"], "name": row["name"],
            "supplier": entry["supplier"], "code": entry["code"], "folder": entry["folder"],
            "tier": tier, "score": score,
            "had_description": bool((row.get("description") or "").strip()),
            "folder_description": desc,
            "attributes": entry["attributes"], "colors": entry["colors"],
            "source_images_abs": srcs, "dest_files_abs": dest_files, "dest_urls": dest_urls,
        })
        tier_stats[tier] += 1

    with_desc_after = sum(1 for a in assignments if a["had_description"] or a["folder_description"].strip())
    desc_filled = sum(1 for a in assignments if not a["had_description"] and a["folder_description"].strip())
    report = {
        "pending_without_picture": len(pending),
        "assigned_picture": len(assignments),
        "assigned_picture_and_has_description_after": with_desc_after,
        "description_filled": desc_filled,
        "still_without_picture": len(pending) - len(assignments),
        "still_without_description_among_pending": sum(
            1 for r in pending if not (r.get("description") or "").strip()
        ) - desc_filled,
        "by_tier": dict(tier_stats),
        "by_supplier": dict(Counter(a["supplier"] for a in assignments)),
        "apply": APPLY,
    }
    with open(os.path.join(OUT_DIR, "picture-assignments.json"), "w", encoding="utf-8") as f:
        json.dump(assignments, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, "picture-report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    for tier in ("code_concat", "ref_fourn", "ean", "name_fuzzy"):
        samples = [a for a in assignments if a["tier"] == tier][:4]
        for a in samples:
            print(f"  [{tier}] {a['ref']} {a['name'][:60]!r} -> {a['supplier']}:{a['code']} "
                  f"folder={a['folder']} score={a['score']} imgs={len(a['dest_urls'])}")

    if not APPLY:
        print("dry-run only: pass --apply to copy images and update DB")
        return 0

    copied = 0
    for a in assignments:
        for src, dst in zip(a["source_images_abs"], a["dest_files_abs"]):
            if os.path.isfile(dst) and os.path.getsize(dst) == os.path.getsize(src):
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            import shutil
            shutil.copy2(src, dst)
            copied += 1
    print(f"images copied: {copied}")

    lines = ["BEGIN;"]
    for a in assignments:
        slug = a["slug"]
        urls = a["dest_urls"]
        chars = [
            {"label": str(k), "value": str(v)[:255]}
            for k, v in (a["attributes"] or {}).items()
        ]
        lines.append(
            "UPDATE storefront_product_view SET "
            f"image_path={sql_str(urls[0])}, "
            f"images={sql_str(json.dumps(urls, ensure_ascii=False))}::json, "
            f"additional_images={sql_str(json.dumps(urls[1:], ensure_ascii=False))}::json, "
            f"description=CASE WHEN description='' THEN {sql_str(a['folder_description'][:20000])} ELSE description END, "
            f"technical_info=CASE WHEN technical_info='' THEN {sql_str(a['folder_description'][:20000])} ELSE technical_info END, "
            f"brand=CASE WHEN brand='' THEN {sql_str(a['supplier'])} ELSE brand END, "
            f"supplier_reference=COALESCE(supplier_reference, {sql_str(a['code'])}), "
            f"attributes=CASE WHEN attributes::text='{{}}' THEN {sql_str(json.dumps(a['attributes'] or {}, ensure_ascii=False))}::json ELSE attributes END, "
            f"colors=CASE WHEN colors::text='[]' THEN {sql_str(json.dumps(a['colors'] or [], ensure_ascii=False))}::json ELSE colors END, "
            f"characteristics=CASE WHEN characteristics::text='[]' THEN {sql_str(json.dumps(chars, ensure_ascii=False))}::json ELSE characteristics END "
            f"WHERE slug={sql_str(slug)} AND image_path='';"
        )
        lines.append(
            "INSERT INTO catalog_audit_log (id, action, target_type, target_slug, actor_id, reason, created_at) "
            f"VALUES (gen_random_uuid(), 'DOLIBARR_PICTURE_ASSIGNED', 'product', {sql_str(slug)}, "
            f"'system:dolibarr-import', {sql_str('Picture from ' + a['supplier'] + ' folder ' + a['folder'] + ' via ' + a['tier'] + ' ref ' + a['ref'])}, now());"
        )
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "picture-updates.sql"), "w", encoding="utf-8") as f:
        f.write(sql_text)
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app",
         "-v", "ON_ERROR_STOP=1", "-q"],
        cwd=BACKEND, input=sql_text.encode("utf-8"), capture_output=True, timeout=300,
    )
    if r.returncode != 0:
        print(r.stderr.decode("utf-8", "replace"), file=sys.stderr)
        raise SystemExit("DB update failed (images copied are harmless, re-run is idempotent)")
    print(f"DB updated for {len(assignments)} products")
    return 0


if __name__ == "__main__":
    sys.exit(main())
