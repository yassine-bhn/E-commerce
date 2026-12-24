#!/usr/bin/env python3
"""Copy fiche-technique PDFs from the marque scrape folders into
public/uploads and fill the downloads column for pending imported
products that already have a picture but no documents yet.

Matching is by supplier code (the same code used for the picture),
resolved through the catalogue indexes built by match.py helpers.
Documents come from each folder's product.json `documents_saved`
(SOPAL / NOBILI / SANINDUSA). Dry-run by default; --apply copies the
files and updates the DB (downloads fill-empty only) with one audit
row per product. Idempotent.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from collections import Counter

BASE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(BASE, "..", ".."))
OUT_DIR = os.path.join(BASE, "out")
APPLY = "--apply" in sys.argv

_spec = importlib.util.spec_from_file_location("dolibarr_match", os.path.join(BASE, "match.py"))
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


def load_pending():
    sql = (
        "SELECT COALESCE(json_agg(row_to_json(t)),'[]'::json) FROM ("
        "SELECT slug, ref, name, brand, supplier_reference, image_path"
        " FROM storefront_product_view"
        " WHERE submitted_by='system:dolibarr-import' AND image_path<>''"
        " AND downloads::text='[]' ORDER BY ref) t;"
    )
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app", "-At", "-c", sql],
        cwd=BACKEND, capture_output=True, text=True, timeout=120,
    )
    if r.returncode != 0:
        print(r.stderr, file=sys.stderr)
        raise SystemExit("could not export pending products from DB")
    return json.loads(r.stdout.strip() or "[]")


def sql_str(s):
    return "'" + (s or "").replace("'", "''") + "'"


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    pending = load_pending()
    print(f"pending with picture and no downloads: {len(pending)}")
    index, _ean = M.build_code_index()

    assignments = []
    stats = Counter()
    for row in pending:
        code = row.get("supplier_reference") or ""
        entries = []
        seen = set()
        for k in {M.norm_key(code), M.norm_key(code).lstrip("0")}:
            for e in index.get(k, []):
                if id(e) not in seen:
                    seen.add(id(e))
                    entries.append(e)
        if not entries:
            stats["no_folder_match"] += 1
            continue
        entries.sort(key=lambda e: (M.SUPPLIER_PRIORITY.index(e["supplier"]) if hasattr(M, "SUPPLIER_PRIORITY") else 99, e["folder"]))
        entry = entries[0]
        pj = os.path.join(entry["folder_abs"], "product.json")
        if not os.path.isfile(pj):
            stats["no_product_json"] += 1
            continue
        try:
            data = json.load(open(pj, encoding="utf-8"))
        except Exception:
            stats["bad_product_json"] += 1
            continue
        docs = []
        for d in data.get("documents_saved") or []:
            rel = d.get("file")
            if not rel:
                continue
            root = M.CATALOGUES[entry["supplier"]]
            cands = [
                os.path.join(root, rel),
                os.path.join(entry["folder_abs"], rel),
                os.path.join(entry["folder_abs"], "documents", os.path.basename(rel)),
            ]
            hit = next((c for c in cands if os.path.isfile(c)), None)
            if hit:
                docs.append({
                    "src": hit,
                    "label": (d.get("label") or "Fiche technique").strip() or "Fiche technique",
                })
        if not docs:
            stats["no_documents"] += 1
            continue
        slug = row["slug"]
        key = entry["supplier"].lower()
        dests = []
        for doc in docs:
            fname = os.path.basename(doc["src"])
            dests.append({
                "src": doc["src"], "label": doc["label"],
                "url": f"/uploads/catalogue/{key}/{slug}/{fname}",
                "dst": os.path.join(BACKEND, "public", "uploads", "catalogue", key, slug, fname),
            })
        assignments.append({"slug": slug, "ref": row["ref"], "name": row["name"],
                            "supplier": entry["supplier"], "code": entry["code"],
                            "folder": entry["folder"], "docs": dests})
        stats[f"matched:{entry['supplier']}"] += 1

    report = {
        "pending_with_picture_no_downloads": len(pending),
        "with_fiche_from_folders": len(assignments),
        "pdf_files": sum(len(a["docs"]) for a in assignments),
        "stats": dict(stats),
        "apply": APPLY,
    }
    with open(os.path.join(OUT_DIR, "fiche-assignments.json"), "w", encoding="utf-8") as f:
        json.dump(assignments, f, ensure_ascii=False, indent=1)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    for a in assignments[:10]:
        print(f"  {a['ref']} {a['name'][:50]!r} -> {a['supplier']} {a['code']} docs={[d['label'] for d in a['docs']]}")

    if not APPLY:
        print("dry-run only: pass --apply to copy PDFs and update DB")
        return 0

    copied = 0
    lines = ["BEGIN;"]
    for a in assignments:
        downloads = []
        for d in a["docs"]:
            if not (os.path.isfile(d["dst"]) and os.path.getsize(d["dst"]) == os.path.getsize(d["src"])):
                os.makedirs(os.path.dirname(d["dst"]), exist_ok=True)
                shutil.copy2(d["src"], d["dst"])
                copied += 1
            downloads.append({"name": d["label"], "url": d["url"], "type": "pdf"})
        lines.append(
            "UPDATE storefront_product_view SET "
            f"downloads={sql_str(json.dumps(downloads, ensure_ascii=False))}::json "
            f"WHERE slug={sql_str(a['slug'])} AND downloads::text='[]';"
        )
        lines.append(
            "INSERT INTO catalog_audit_log (id, action, target_type, target_slug, actor_id, reason, created_at) "
            f"VALUES (gen_random_uuid(), 'DOLIBARR_FICHE_ADDED', 'product', {sql_str(a['slug'])}, "
            f"'system:dolibarr-import', {sql_str('Fiche technique from ' + a['supplier'] + ' folder ' + a['folder'] + ' ref ' + a['ref'])}, now());"
        )
    lines.append("COMMIT;")
    sql_text = "\n".join(lines)
    with open(os.path.join(OUT_DIR, "fiche-updates.sql"), "w", encoding="utf-8") as f:
        f.write(sql_text)
    r = subprocess.run(
        ["docker", "compose", "exec", "-T", "database", "psql", "-U", "app", "-d", "app",
         "-v", "ON_ERROR_STOP=1", "-q"],
        cwd=BACKEND, input=sql_text.encode("utf-8"), capture_output=True, timeout=300,
    )
    if r.returncode != 0:
        print(r.stderr.decode("utf-8", "replace")[:2000], file=sys.stderr)
        raise SystemExit("DB update failed (copied files are harmless, re-run is idempotent)")
    print(f"PDFs copied: {copied}, DB updated for {len(assignments)} products")
    return 0


if __name__ == "__main__":
    sys.exit(main())
