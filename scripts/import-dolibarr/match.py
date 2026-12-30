#!/usr/bin/env python3
"""Build the Dolibarr -> storefront_product_view import manifest.

Source of truth for product data is the Dolibarr MySQL dump
(llx_product = ref/label/prices/VAT/barcode/stock, llx_categorie +
llx_categorie_product, llx_product_fournisseur_price, llx_societe,
llx_product_stock). Pictures and rich descriptions come from the
supplier scrape folders in nobili-scrapping (sopal_catalogue,
cbm_catalogue, nobili_catalogue, sanindusa_catalogue), matched by
supplier code found in the Dolibarr label (SOP<code>, Nobili/CBM
codes, Sanindusa refs/EAN), plus the proven import-cbm / import-sopal
manifests from the previous passes.

Every dump product gets a manifest row (matched or not): unmatched
products are imported anyway with the dump label/description and no
picture. The importer (import.php) de-duplicates on the Dolibarr ref.

Outputs in out/: manifest.json (importer input),
summary.json, unmatched.csv, review.csv.
"""
import csv
import json
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(BASE, "..", ".."))
WORKSPACE = os.path.abspath(os.path.join(BACKEND, ".."))
SCRAPING = os.path.join(WORKSPACE, "nobili-scrapping")

DUMP_PATH = os.environ.get(
    "DOLIBARR_SQL",
    "/home/yassine/Downloads/mysqldump_zidane_energie_16.0.1_202612151419.sql",
)
CATALOGUES = {
    "SOPAL": os.environ.get("SOPAL_CATALOGUE_DIR", os.path.join(SCRAPING, "sopal_catalogue")),
    "CBM": os.environ.get("CBM_CATALOGUE_DIR", os.path.join(SCRAPING, "cbm_catalogue")),
    "NOBILI": os.environ.get("NOBILI_CATALOGUE_DIR", os.path.join(SCRAPING, "nobili_catalogue")),
    "SANINDUSA": os.environ.get("SANINDUSA_CATALOGUE_DIR", os.path.join(SCRAPING, "sanindusa_catalogue")),
}
SUPPLIER_PRIORITY = ["SOPAL", "CBM", "NOBILI", "SANINDUSA"]  # CBM folders reuse proven Tunisian pictures
UPLOAD_KEY = {"SOPAL": "sopal", "CBM": "cbm", "NOBILI": "nobili", "SANINDUSA": "sanindusa"}
MAX_IMAGES = 4
NOBILI_MAX_IMAGES = 2
OUT_DIR = os.path.join(BASE, "out")
SNAPSHOT_PATH = os.environ.get("TARGET_SNAPSHOT", os.path.join(OUT_DIR, "target-snapshot.tsv"))


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def norm_text(s):
    s = (s or "").lower().replace("œ", "oe")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", s)).strip()


def norm_key(s):
    """Lookup key for supplier codes: lowercase alphanumerics only."""
    s = (s or "").lower().replace("œ", "oe")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", s)


def slugify(s):
    s = norm_text(s)
    return s.replace(" ", "-")[:80].strip("-") or "product"


def strip_html(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")
    return re.sub(r"\s+", " ", s).strip()


def trunc(s, n):
    s = (s or "").strip()
    return s[:n]


# --------------------------------------------------------------------------- #
# Dolibarr dump parsing (mysqldump INSERT tuples, MySQL string escapes)
# --------------------------------------------------------------------------- #
def _tuples(stmt):
    vi = stmt.upper().find(" VALUES ")
    if vi >= 0:
        stmt = stmt[vi + 8:]
    tuples, i, n, cur, inq, vals, field = [], 0, len(stmt), False, False, [], ""
    while i < n:
        c = stmt[i]
        if inq:
            if c == "\\" and i + 1 < n:
                field += c + stmt[i + 1]
                i += 2
                continue
            if c == "'":
                if i + 1 < n and stmt[i + 1] == "'":
                    field += c + stmt[i + 1]
                    i += 2
                    continue
                inq = False
                field += c
                i += 1
                continue
            field += c
            i += 1
            continue
        if c == "'":
            inq = True
            field += c
        elif c == "(" and not cur:
            cur, vals, field = True, [], ""
        elif c == ")" and cur:
            vals.append(field.strip())
            tuples.append(vals)
            cur, field = False, ""
        elif c == "," and cur:
            vals.append(field.strip())
            field = ""
        elif cur:
            field += c
        i += 1
    return tuples


def _unq(v):
    if v is None:
        return None
    v = v.strip()
    if v == "NULL":
        return None
    if len(v) >= 2 and v[0] == "'" and v[-1] == "'":
        s = v[1:-1]
        return (s.replace("\\'", "'").replace('\\"', '"').replace("\\n", "\n")
                 .replace("\\r", "").replace("\\Z", "\x1a").replace("\\\\", "\\"))
    return v


class Dump:
    def __init__(self, path):
        self.text = open(path, encoding="utf-8", errors="replace").read()
        self.lines = self.text.splitlines()

    def cols(self, tbl):
        m = re.search(r"CREATE TABLE `" + tbl + r"` \((.*?)\n\) ENGINE", self.text, re.S)
        cols = []
        for line in m.group(1).splitlines():
            mm = re.match(r"\s*`([^`]+)`\s", line)
            if mm:
                cols.append(mm.group(1))
        return cols

    def rows(self, tbl):
        cols = self.cols(tbl)
        out, bad = [], 0
        for line in self.lines:
            if line.startswith("INSERT INTO `" + tbl + "`"):
                for t in _tuples(line):
                    if len(t) != len(cols):
                        bad += 1
                        continue
                    out.append({c: _unq(v) for c, v in zip(cols, t)})
        if bad:
            print(f"WARNING {tbl}: {bad} tuples with unexpected field count skipped", file=sys.stderr)
        return out


# --------------------------------------------------------------------------- #
# Supplier catalogue folders -> code index
# --------------------------------------------------------------------------- #
def _entry(supplier, code, folder_name, folder_abs, name, description, images_abs,
           attributes=None, colors=None, labels=None, raw_category=""):
    return {
        "supplier": supplier,
        "code": code,
        "folder": folder_name,
        "folder_abs": folder_abs,
        "name": name or "",
        "description": (description or "").strip(),
        "images_abs": images_abs,
        "attributes": attributes or {},
        "colors": colors or [],
        "labels": labels or [],
        "raw_category": raw_category or "",
    }


def _resolve_images(root, folder_name, folder_abs, rels, cap):
    out, seen = [], set()
    for rel in rels:
        if not rel:
            continue
        cands = [
            os.path.join(folder_abs, rel),
            os.path.join(root, rel),
            os.path.join(folder_abs, "images", os.path.basename(rel)),
        ]
        hit = next((c for c in cands if os.path.isfile(c)), None)
        if hit and hit not in seen:
            seen.add(hit)
            out.append(hit)
        if len(out) >= cap:
            break
    return out


def _walk_product_jsons(root):
    paths = []
    for dirpath, dirnames, files in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith("_")]
        if "product.json" in files:
            paths.append(os.path.join(dirpath, "product.json"))
    return sorted(paths)


def _load_json(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return None


def index_cbm(root):
    entries = []
    products = []
    agg = os.path.join(root, "products.json")
    if os.path.isfile(agg):
        data = _load_json(agg) or {}
        products = data.get("products") or []
    if not products:
        for p in _walk_product_jsons(root):
            j = _load_json(p)
            if j:
                products.append(j)
    for j in products:
        folder = j.get("folder") or ""
        folder_abs = os.path.join(root, folder)
        rels = [i.get("local_path") for i in (j.get("local_images") or []) if i.get("local_path")]
        desc = (j.get("short_description") or j.get("description") or "").strip()
        attrs = j.get("attributes") or {}
        brand = attrs.get("Marque") or attrs.get("Brand") or j.get("brand") or ""
        codes = [j.get("reference"), j.get("sku")]
        if j.get("name") and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./_-]{2,}", j.get("name") or ""):
            codes.append(j.get("name"))
        for var in j.get("variations") or []:
            if var.get("sku"):
                codes.append(var["sku"])
        for code in codes:
            if code:
                entries.append(_entry("CBM", str(code).strip(), folder, folder_abs,
                                      j.get("name"), desc,
                                      _resolve_images(root, folder, folder_abs, rels, MAX_IMAGES),
                                      attrs, j.get("colors") or [], j.get("labels") or [],
                                      brand))
    return entries


def _desc_with_features(desc, feats):
    desc = (desc or "").strip()
    extra = [f.strip() for f in (feats or []) if f and f.strip() and f.strip() != desc]
    if extra:
        desc = (desc + "\n" + "\n".join(extra)).strip() if desc else "\n".join(extra)
    return desc


def index_sopal(root):
    entries = []
    for p in _walk_product_jsons(root):
        j = _load_json(p)
        if not j:
            continue
        folder = j.get("folder") or os.path.basename(os.path.dirname(p))
        folder_abs = os.path.join(root, folder)
        rels = [x.get("file") for x in (j.get("images_saved") or []) if x.get("file")]
        desc = _desc_with_features(j.get("description"), j.get("features"))
        codes = [j.get("ref")]
        for c in j.get("codes") or []:
            codes.append(c)
        for code in codes:
            if code and str(code).strip():
                entries.append(_entry("SOPAL", str(code).strip(), folder, folder_abs,
                                      j.get("name"), desc,
                                      _resolve_images(root, folder, folder_abs, rels, 3),
                                      {}, [], [],
                                      f"{j.get('category') or ''}/{j.get('subcategory') or ''}"))
    return entries


def index_nobili(root):
    entries = []
    for p in _walk_product_jsons(root):
        j = _load_json(p)
        if not j or not j.get("code"):
            continue
        folder = j.get("folder") or os.path.basename(os.path.dirname(p))
        folder_abs = os.path.join(root, folder)
        saved = j.get("images_saved") or []
        hd = [x.get("file") for x in saved if x.get("kind") == "hd" and x.get("file")]
        rest = [x.get("file") for x in saved if x.get("kind") != "hd" and x.get("file")]
        rels = (hd + rest)[:NOBILI_MAX_IMAGES]
        desc = _desc_with_features(j.get("description"), j.get("features"))
        entries.append(_entry("NOBILI", str(j["code"]).strip(), folder, folder_abs,
                              j.get("slug") or folder, desc,
                              _resolve_images(root, folder, folder_abs, rels, NOBILI_MAX_IMAGES),
                              {}, [], [], j.get("category") or ""))
    return entries


def index_sanindusa(root):
    entries = []
    for p in _walk_product_jsons(root):
        j = _load_json(p)
        if not j:
            continue
        folder = j.get("folder") or os.path.basename(os.path.dirname(p))
        folder_abs = os.path.join(root, folder)
        rels = [x.get("file") for x in (j.get("images_saved") or []) if x.get("file")]
        desc = (j.get("description") or "").strip()
        if desc.lower().startswith("produit discontinué") or desc.lower().startswith("produto descontinuado"):
            desc = ""
        desc = _desc_with_features(desc, j.get("features"))
        chars = {}
        for ch in j.get("characteristics") or []:
            if ch.get("name"):
                chars[ch["name"]] = ch.get("value") or ""
        colors = [c.get("name") for c in (j.get("colors") or []) if c.get("name")]
        codes = [j.get("reference"), j.get("reference_base")]
        for var in j.get("variants") or []:
            if var.get("ref"):
                codes.append(var["ref"])
        for code in codes:
            if code and str(code).strip():
                entries.append(_entry("SANINDUSA", str(code).strip(), folder, folder_abs,
                                      j.get("name"), desc,
                                      _resolve_images(root, folder, folder_abs, rels, 3),
                                      chars, colors, [], j.get("primary_category") or ""))
        # EAN tier: variant EANs indexed under ean:<digits>
        base = entries[-len(codes):] if codes else []
        for var in j.get("variants") or []:
            ean = re.sub(r"\D", "", var.get("ean") or "")
            if len(ean) >= 8 and base:
                for e in base:
                    e["_ean_keys"] = e.get("_ean_keys", []) + [ean]
    return entries


def build_code_index():
    index = defaultdict(list)
    ean_index = defaultdict(list)
    loaders = {"CBM": index_cbm, "SOPAL": index_sopal, "NOBILI": index_nobili, "SANINDUSA": index_sanindusa}
    for supplier in ["SOPAL", "CBM", "NOBILI", "SANINDUSA"]:
        entries = loaders[supplier](CATALOGUES[supplier])
        print(f"{supplier}: {len(entries)} coded entries from {CATALOGUES[supplier]}")
        for e in entries:
            k = norm_key(e["code"])
            if k:
                index[k].append(e)
                kz = k.lstrip("0")
                if kz and kz != k:
                    index[kz].append(e)
            for ean in e.get("_ean_keys", []):
                ean_index[ean].append(e)
    return index, ean_index


# --------------------------------------------------------------------------- #
# Previous import-cbm / import-sopal manifests (proven matches)
# --------------------------------------------------------------------------- #
def load_previous_manifests(ref):
    """ref -> dict(supplier, code, category_slug, subcategory, description,
    folder, images_abs, attributes, colors, labels, brand)"""
    out = {}
    cbm_root = CATALOGUES["CBM"]
    for fn in ["import.json", "import_review.json"]:
        path = os.path.join(BACKEND, "scripts/import-cbm/out", fn)
        if not os.path.isfile(path):
            continue
        for r in json.load(open(path, encoding="utf-8")):
            folder = r.get("cbm_folder") or ""
            folder_abs = os.path.join(cbm_root, folder)
            imgs = _resolve_images(cbm_root, folder, folder_abs, r.get("cbm_local_images") or [], MAX_IMAGES)
            out.setdefault(r["csv_ref"], {
                "supplier": "CBM", "code": r.get("cbm_ref"), "brand": "CBM",
                "category_slug": r.get("category_slug"), "subcategory": r.get("subcategory"),
                "description": (r.get("cbm_description") or r.get("csv_description") or "").strip(),
                "folder": folder, "images_abs": imgs,
                "attributes": r.get("cbm_attributes") or {}, "colors": r.get("cbm_colors") or [],
                "labels": r.get("cbm_labels") or [],
            })
    sop_root = CATALOGUES["SOPAL"]
    for fn in ["import.json", "import-missing.json"]:
        path = os.path.join(BACKEND, "scripts/import-sopal/out", fn)
        if not os.path.isfile(path):
            continue
        for r in json.load(open(path, encoding="utf-8")):
            folder = r.get("sopal_folder") or ""
            folder_abs = os.path.join(sop_root, folder)
            imgs = _resolve_images(sop_root, folder, folder_abs, r.get("sopal_local_images") or [], 3)
            out.setdefault(r["csv_ref"], {
                "supplier": "SOPAL", "code": r.get("sopal_ref"), "brand": "SOPAL",
                "category_slug": r.get("category_slug"), "subcategory": r.get("subcategory"),
                "description": (r.get("sopal_description") or "").strip(),
                "folder": folder, "images_abs": imgs,
                "attributes": {}, "colors": [], "labels": [],
            })
    print(f"previous manifests: {len(out)} refs")
    return out


# --------------------------------------------------------------------------- #
# Classification (merged import-cbm + import-sopal keyword rules, extended)
# --------------------------------------------------------------------------- #
LEAF_MAP = {
    "tube": ("plomberie", "tubes"), "cuivre": ("plomberie", "tubes"),
    "multicouches": ("plomberie", "tubes"), "pvc": ("plomberie", "tubes"),
    "ppr": ("plomberie", "tubes"), "gorges": ("plomberie", "tubes"),
    "begataire": ("plomberie", "tubes"),
    "accessoirs laiton": ("plomberie", "accessoirs"),
    "collecteurs": ("plomberie", "raccord"),
    "les vannes multicouches": ("plomberie", "robinet"),
    "les vannes sheriqles": ("plomberie", "robinet"),
    "les vannes sheriques": ("plomberie", "robinet"),
    "les accesoi_res vis": ("plomberie", "raccord"),
    "les accessoires vis": ("plomberie", "raccord"),
    "les accessoires a sertir": ("plomberie", "raccord"),
    "les accessoires cuivres": ("plomberie", "raccord"),
    "les accessoires begataires": ("plomberie", "raccord"),
    "redictions laiton": ("plomberie", "raccord"),
    "accessoires pvc": ("plomberie", "accessoirs"),
    "accessoires ppr": ("plomberie", "accessoirs"),
    "les coudes 90": ("plomberie", "raccord"), "les coudes 45": ("plomberie", "raccord"),
    "les y": ("plomberie", "raccord"), "les t": ("plomberie", "raccord"),
    "redictions": ("plomberie", "raccord"), "colle tangit": ("plomberie", "accessoirs"),
    "raccord male": ("plomberie", "raccord"), "raccord femelle": ("plomberie", "raccord"),
    "raccord 3 pieces": ("plomberie", "raccord"),
    "les accessoires sale de bain": ("plomberie", "Acessoir salle de bain"),
    "accessoire salle de bain miro europe": ("plomberie", "Acessoir salle de bain"),
    "serie michigan": ("plomberie", "Acessoir salle de bain"),
    "serie como": ("plomberie", "Acessoir salle de bain"),
    "lesa": ("plomberie", "Acessoir salle de bain"),
    "bras avec rainshower": ("plomberie", "Acessoir salle de bain"),
    "colonne de douche": ("plomberie", "Acessoir salle de bain"),
    "ensemble de douche": ("plomberie", "Acessoir salle de bain"),
    "robinet et shut-off": ("plomberie", "robinet"),
    "seche serviette": ("chaufferie", "Séche serviette"),
    "element radiateur": ("chaufferie", "radiateurs"),
    "chauffages radiateur": ("chaufferie", "radiateurs"),
    "chaudieres": ("chaufferie", "chaudieres"),
    "chauffe eaux": ("chaufferie", "chauffe-eaux"),
    "accessoires radiateurs": ("chaufferie", "accessoires radiateurs"),
    "thermostats": ("chaufferie", "thermostats"),
    "chauffages par le sol": ("chaufferie", "chauffage par le sol"),
    "les panneaux isolants": ("chaufferie", "chauffage par le sol"),
    "les tubes antioxygenes per": ("chaufferie", "tubes"),
    "les collecteurs chauffages par le sol": ("chaufferie", "raccord"),
    "les accessoires chauffages par le sol": ("chaufferie", "accessoirs"),
    "chaufferie locale technique": ("chaufferie", "chaufferie locale technique"),
    "les pompes circulateur": ("chaufferie", "pompes circulateur"),
    "collecteurs hydrolyques": ("chaufferie", "collecteurs hydrauliques"),
    "les accessoires chaufferies": ("chaufferie", "accessoires chaufferie"),
    "les groupes de pompes": ("chaufferie", "groupes de pompes"),
    "les piscines": ("pisines", "installation"),
    "les climatiseurs": ("chaufferie", "climatisation"),
    "les clims": ("chaufferie", "climatisation"),
    "thermostats ventilo clim": ("chaufferie", "thermostats"),
    "les pompes a chaleurs": ("chaufferie", "pompes a chaleur"),
    "les ventillots climatiseurs": ("chaufferie", "climatisation"),
    "les ventlots climatiseurs": ("chaufferie", "climatisation"),
    "les gaines climatiseurs": ("chaufferie", "gaines climatiseur"),
    "les accessoires climatisuers": ("chaufferie", "accessoires climatiseur"),
    "les accessoires climatiseurs": ("chaufferie", "accessoires climatiseur"),
}
BRAND_LEAVES = {"sopale", "sopal", "nobili", "sanindusa", "robinetrie"}


def classify_keywords(text_norm, is_service=False, dump_slug=None):
    t = " " + text_norm + " "
    P = "plomberie"
    if "seche serviette" in t or "seche serviettes" in t:
        return ("chaufferie", "Séche serviette")
    if "piscine" in t or "bassin" in t:
        return ("pisines", "installation")
    if "mitigeur" in t and ("cuisine" in t or "evier" in t):
        return (P, "Mitigeur cuisine")
    if "evier" in t or "cuisine" in t:
        return (P, "Mitigeur cuisine")
    if "relevage" in t:
        return (P, "accessoirs")
    if "lavabo" in t or "vasque" in t:
        return (P, "lavabo et lavabo long")
    if "colonne" in t or "colone" in t:
        return (P, "colones")
    if "bidet" in t:
        return (P, "Mitigeur douches et bains de douches")
    if "mitigeur" not in t:
        if "radiateur" in t:
            return ("chaufferie", "radiateurs")
        if "chaudiere" in t:
            return ("chaufferie", "chaudieres")
        if "chauffe eau" in t or "cumulus" in t or "ballon eau chaude" in t:
            return ("chaufferie", "chauffe-eaux")
        if "climatiseur" in t or "climatisation" in t or re.search(r"\bclim\b", t) \
                or "btu" in t or "split" in t or "unite interieure" in t or "unite exterieure" in t:
            return ("chaufferie", "climatisation")
        if "pompe" in t:
            if "piscine" in t or "filtre" in t or "skimmer" in t:
                return ("pisines", "installation")
            return ("chaufferie", "pompes circulateur")
        if "thermostat" in t:
            return ("chaufferie", "thermostats")
    if any(k in t for k in ["flexible", "douchette", "tablette", "etagere", "derouleur", "collier", "flotteur"]) \
            or "barre" in t or "support" in t or "pomme" in t or "prise d eau" in t \
            or "porte " in t or "miroir" in t or "kit douchette" in t or "ensemble de douche" in t:
        return (P, "Acessoir salle de bain")
    if "toilette" in t and ("mitigeur" in t or "robinet" in t or "melangeur" in t):
        return (P, "Mitigeur douches et bains de douches")
    if "douche" in t or "bain" in t or "mitigeur" in t or "melangeur" in t or "inverseur" in t:
        return (P, "Mitigeur douches et bains de douches")
    if "robinet" in t or "vanne" in t or "cartouche" in t or "volant" in t:
        return (P, "robinet")
    if any(k in t for k in ["lampe", "ampoule", "lustre", "eclairage", "interrupteur", "disjoncteur", "spot", "projecteur"]):
        return ("electricite", "Electrique")
    if "siphon" in t or "vidage" in t or "bonde" in t or "caniveau" in t:
        return (P, "accessoirs")
    if any(k in t for k in ["tube", "pvc", "pehd", "cuivre", "multicouche", "evacuation"]):
        return (P, "tubes")
    if any(k in t for k in ["raccord", "coude", "manchon", "reduction", "collect", "bouchon", "mamelon"]):
        return (P, "raccord")
    if "wc" in t or "urinoir" in t or "toilette" in t:
        return (P, "toilettes")
    if "cuvette" in t:
        return (P, "cuvettes")
    if is_service:
        slug = dump_slug or P
        return (slug, "Electrique" if slug == "electricite" else "installation")
    return (None, None)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def load_snapshot():
    slugs, refs = {}, set()
    if os.path.isfile(SNAPSHOT_PATH):
        for line in open(SNAPSHOT_PATH, encoding="utf-8"):
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 2:
                slugs.setdefault(parts[0], parts[1])
                refs.add(parts[1])
    print(f"target snapshot: {len(refs)} refs, {len(slugs)} slugs")
    return slugs, refs


def main():
    dump = Dump(DUMP_PATH)
    products = dump.rows("llx_product")
    cats = {int(r["rowid"]): r for r in dump.rows("llx_categorie")}
    links = defaultdict(list)
    for l in dump.rows("llx_categorie_product"):
        links[int(l["fk_product"])].append(int(l["fk_categorie"]))
    fourn = defaultdict(list)
    for r in dump.rows("llx_product_fournisseur_price"):
        fourn[int(r["fk_product"])].append(r)
    socs = {int(r["rowid"]): (r.get("nom") or "") for r in dump.rows("llx_societe")}
    stock_sum = defaultdict(float)
    for r in dump.rows("llx_product_stock"):
        try:
            stock_sum[int(r["fk_product"])] += float(r["reel"] or 0)
        except (TypeError, ValueError):
            pass
    print(f"dump: {len(products)} products, {len(cats)} categories, {len(links)} linked products")

    def cat_chain(cat_id):
        chain, seen, cur = [], set(), cat_id
        while cur in cats and cur not in seen:
            seen.add(cur)
            chain.append(cats[cur])
            parent = cats[cur].get("fk_parent")
            cur = int(parent) if parent and str(parent) != "0" else None
        return chain  # leaf -> ... -> root

    def root_slug(chain):
        if not chain:
            return None
        root_label = norm_text(chain[-1]["label"])
        if root_label == "plomberie":
            return "plomberie"
        if root_label == "chauffage":
            return "chaufferie"
        labels = " ".join(norm_text(c["label"]) for c in chain)
        if "piscine" in labels:
            return "pisines"
        return "chaufferie"  # Fluide / climatiseurs branch

    index, ean_index = build_code_index()
    prev = load_previous_manifests(products)
    existing_slugs, existing_refs = load_snapshot()
    assigned_slugs = {}

    def unique_slug(base, ref):
        base = trunc(base, 100)
        cand = base
        if cand in assigned_slugs and assigned_slugs[cand] != ref:
            cand = f"{base}-{ref.lstrip('0') or '0'}"[:120]
        n = 2
        while (cand in existing_slugs and existing_slugs[cand] != ref) or \
                (cand in assigned_slugs and assigned_slugs[cand] != ref):
            cand = f"{base}-{ref.lstrip('0') or '0'}-{n}"[:120]
            n += 1
        assigned_slugs[cand] = ref
        return cand

    manifest, unmatched, review = [], [], []
    stats = Counter()

    for p in products:
        rowid = int(p["rowid"])
        ref = (p["ref"] or "").strip()
        label = (p["label"] or "").strip()
        is_service = (p.get("fk_product_type") == "1")
        chain = cat_chain(links[rowid][0]) if links.get(rowid) else []
        leaf_label = chain[0]["label"] if chain else ""
        dump_slug = root_slug(chain)

        # ---- supplier match -------------------------------------------------
        match_info = {"supplier": None, "folder": None, "code": None, "tier": "none",
                      "entry": None, "multi_suppliers": []}
        supplier_ref, supplier_source = None, "none"
        prev_m = prev.get(ref)
        label_norm = norm_text(label)

        if prev_m:
            match_info.update(supplier=prev_m["supplier"], folder=prev_m["folder"],
                              code=prev_m["code"], tier="prev_manifest")
            supplier_ref, supplier_source = prev_m["code"], "prev_manifest"
        else:
            hits = []  # (token_order, entry, tier)
            seen_entries = set()
            sop_m = re.search(r"\bSOP([0-9][0-9A-Z]*)\b", label.upper())
            if sop_m:
                for e in index.get(norm_key(sop_m.group(1)), []):
                    if e["supplier"] == "SOPAL" and id(e) not in seen_entries:
                        seen_entries.add(id(e))
                        hits.append((0, e, "label_sopal_code"))
                if not hits:
                    supplier_ref, supplier_source = sop_m.group(1), "label_sopal_code"
            tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9/\-]{2,}", label)
            for ti, tok in enumerate(tokens):
                if not any(c.isdigit() for c in tok):
                    continue
                if len(norm_key(tok)) < 4:
                    continue
                for e in index.get(norm_key(tok), []) + index.get(norm_key(tok).lstrip("0"), []):
                    if id(e) in seen_entries:
                        continue
                    seen_entries.add(id(e))
                    hits.append((ti + 1, e, "label_token"))
            if not hits:
                barcode = re.sub(r"\D", "", p.get("barcode") or "")
                if len(barcode) == 13 and barcode in ean_index:
                    for e in ean_index[barcode]:
                        if id(e) not in seen_entries:
                            seen_entries.add(id(e))
                            hits.append((99, e, "ean"))
            if hits:
                hits.sort(key=lambda h: (SUPPLIER_PRIORITY.index(h[1]["supplier"]), h[0], h[1]["folder"]))
                chosen = hits[0][1]
                multi = sorted({h[1]["supplier"] for h in hits} - {chosen["supplier"]})
                match_info.update(supplier=chosen["supplier"], folder=chosen["folder"],
                                  code=chosen["code"], tier=hits[0][2], entry=chosen,
                                  multi_suppliers=multi)
                supplier_ref, supplier_source = chosen["code"], "folder"
                distinct_codes = {norm_key(h[1]["code"]) for h in hits if h[1]["supplier"] == chosen["supplier"]}
                if len(distinct_codes) > 1 or multi:
                    review.append({"ref": ref, "name": label, "reason": "multi_match",
                                   "chosen": f"{chosen['supplier']}:{chosen['code']}",
                                   "others": sorted({f"{h[1]['supplier']}:{h[1]['code']}" for h in hits})})
            elif not supplier_ref:
                for f in fourn.get(rowid, []):
                    rf = (f.get("ref_fourn") or "").strip()
                    if rf:
                        supplier_ref, supplier_source = rf, "fournisseur"
                        break

        entry = match_info["entry"]

        # ---- brand -----------------------------------------------------------
        if prev_m:
            brand = prev_m["brand"]
        elif entry:
            brand = entry["supplier"]
        elif supplier_source == "label_sopal_code":
            brand = "SOPAL"
        elif fourn.get(rowid):
            brand = trunc(socs.get(int(fourn[rowid][0]["fk_soc"] or 0), ""), 64)
        else:
            brand = ""

        # ---- category ---------------------------------------------------------
        if prev_m and prev_m.get("category_slug"):
            category_slug, subcategory = prev_m["category_slug"], prev_m["subcategory"]
            cls_source = "prev_manifest"
        else:
            leaf_key = norm_text(leaf_label)
            kw_text = label_norm
            if entry:
                kw_text += " " + norm_text(entry.get("raw_category") or "")
            kw = classify_keywords(kw_text, is_service, dump_slug)
            if leaf_key in LEAF_MAP:
                category_slug, subcategory = LEAF_MAP[leaf_key]
                cls_source = "dump_category"
            elif kw[0]:
                category_slug, subcategory = kw
                cls_source = "keyword"
                if dump_slug and leaf_label and leaf_key not in BRAND_LEAVES:
                    # Root from Dolibarr wins for the slug; keep keyword family.
                    category_slug = dump_slug
            elif chain:
                category_slug = dump_slug
                subcategory = trunc(leaf_label, 128)
                cls_source = "dump_category"
            elif is_service:
                category_slug, subcategory = "plomberie", "installation"
                cls_source = "fallback_service"
            else:
                category_slug, subcategory = "plomberie", "accessoirs"
                cls_source = "fallback"

        # ---- description / attributes -----------------------------------------
        desc = ""
        if prev_m:
            desc = prev_m["description"]
        elif entry:
            desc = entry["description"]
        if not desc:
            desc = strip_html(p.get("description") or p.get("note_public") or "")
        attributes = {}
        colors, labels = [], []
        if prev_m:
            attributes, colors, labels = prev_m["attributes"], prev_m["colors"], prev_m["labels"]
        elif entry:
            attributes, colors, labels = entry["attributes"], entry["colors"], entry["labels"]
        characteristics = [
            {"label": str(k), "value": str(v)[:255]}
            for k, v in attributes.items()
        ]
        if entry and entry["supplier"] == "SANINDUSA":
            desc = desc or _desc_with_features("", [f for f in (entry.get("features") or [])])
        material = ""
        dims = ""
        if entry and entry["supplier"] == "SANINDUSA":
            material = trunc(entry["attributes"].get("Matière", "") if isinstance(entry["attributes"], dict) else "", 255)

        # ---- money / stock / ean ----------------------------------------------
        price_ht = (p.get("price") or "").strip()
        price_ttc = (p.get("price_ttc") or "").strip()
        price_missing = not price_ht or float(price_ht or 0) == 0
        vat = (p.get("tva_tx") or "").strip()
        stock_qty = None
        raw_stock = p.get("stock")
        if raw_stock not in (None, ""):
            try:
                stock_qty = int(round(float(raw_stock)))
            except ValueError:
                stock_qty = None
        if stock_qty is None and rowid in stock_sum:
            stock_qty = int(round(stock_sum[rowid]))
        if stock_qty is not None and stock_qty < 0:
            stock_qty = None
        barcode = (p.get("barcode") or "").strip()
        ean = barcode if re.fullmatch(r"\d{8,14}", barcode) else None
        if not ean and entry:
            for ean_key in entry.get("_ean_keys", []):
                ean = ean_key
                break

        # ---- slug + images ------------------------------------------------------
        existing_slug = existing_slugs_inverse(existing_slugs, ref) if ref in existing_refs else None
        if existing_slug:
            slug = existing_slug
            assigned_slugs[slug] = ref
        elif supplier_ref:
            slug = unique_slug(slugify(supplier_ref), ref)
        else:
            base = slugify(label)[:60].rstrip("-")
            slug = unique_slug(f"{base}-{ref.lstrip('0') or '0'}", ref)

        images_abs = []
        if prev_m:
            images_abs = prev_m["images_abs"]
        elif entry:
            images_abs = entry["images_abs"]
        dest_urls, dest_files, src_files = [], [], []
        for src in images_abs:
            url = f"/uploads/catalogue/{UPLOAD_KEY[match_info['supplier']]}/{slug}/{os.path.basename(src)}"
            if len(url) > 255:
                continue
            dest_urls.append(url)
            dest_files.append(os.path.join(BACKEND, "public", url.lstrip("/")))
            src_files.append(src)
        if match_info["supplier"] and not src_files:
            review.append({"ref": ref, "name": label, "reason": "matched_but_no_image_file",
                           "chosen": f"{match_info['supplier']}:{match_info['code']}", "others": []})

        if not match_info["supplier"]:
            unmatched.append({"ref": ref, "name": label,
                              "reason": "no_folder_match" if not is_service else "service_no_folder"})

        row = {
            "dolibarr_rowid": rowid,
            "ref": ref,
            "name": trunc(label, 255),
            "brand": trunc(brand, 64),
            "supplier_reference": trunc(supplier_ref, 64) if supplier_ref else None,
            "supplier_source": supplier_source,
            "category_slug": trunc(category_slug, 64),
            "subcategory": trunc(subcategory, 128),
            "classification_source": cls_source,
            "dump_category_ids": links.get(rowid, []),
            "price_ht_dec": price_ht or "0",
            "price_ttc_dec": price_ttc or "0",
            "vat_rate_dec": vat or "0",
            "price_missing": price_missing,
            "stock_qty": stock_qty,
            "ean": trunc(ean, 64) if ean else None,
            "description": desc[:20000],
            "technical_info": desc[:20000],
            "material": material,
            "dims": dims,
            "attributes": attributes,
            "colors": colors,
            "labels": labels,
            "characteristics": characteristics,
            "slug": slug,
            "image_path": dest_urls[0] if dest_urls else "",
            "images": dest_urls,
            "additional_images": dest_urls[1:],
            "source_images_abs": src_files,
            "dest_files_abs": dest_files,
            "is_service": is_service,
            "existing_in_target": ref in existing_refs,
            "existing_slug": existing_slug,
            "match_supplier": match_info["supplier"],
            "match_code": match_info["code"],
            "match_folder": match_info["folder"],
            "match_tier": match_info["tier"],
            "match_multi_suppliers": match_info["multi_suppliers"],
        }
        manifest.append(row)
        stats[f"match:{match_info['supplier'] or 'NONE'}"] += 1
        stats[f"cls:{cls_source}"] += 1
        if row["existing_in_target"]:
            stats["existing_in_target"] += 1
        if dest_urls:
            stats["with_images"] += 1

    # Invert once is O(n^2) if done per row via helper; build map instead.
    # (existing_slug above uses helper scanning snapshot dict by value.)
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)

    total_bytes = 0
    for r in manifest:
        for s in r["source_images_abs"]:
            try:
                total_bytes += os.path.getsize(s)
            except OSError:
                pass

    with open(os.path.join(OUT_DIR, "unmatched.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["ref", "name", "reason"])
        w.writeheader()
        w.writerows(unmatched)
    with open(os.path.join(OUT_DIR, "review.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["ref", "name", "reason", "chosen", "others"])
        w.writeheader()
        for r in review:
            w.writerow({**r, "others": " | ".join(r["others"])})

    summary = {
        "dump_products": len(manifest),
        "existing_in_target_snapshot": stats["existing_in_target"],
        "new_to_insert": len(manifest) - stats["existing_in_target"],
        "matched_by_supplier": {k[6:]: v for k, v in sorted(stats.items()) if k.startswith("match:")},
        "with_images": stats["with_images"],
        "image_files": sum(len(r["source_images_abs"]) for r in manifest),
        "image_copy_bytes": total_bytes,
        "classification_sources": {k[4:]: v for k, v in sorted(stats.items()) if k.startswith("cls:")},
        "category_counts": Counter(f"{r['category_slug']}/{r['subcategory']}" for r in manifest).most_common(40),
        "price_missing": sum(1 for r in manifest if r["price_missing"]),
        "services": sum(1 for r in manifest if r["is_service"]),
        "supplier_sources": dict(Counter(r["supplier_source"] for r in manifest)),
        "review_rows": len(review),
        "unmatched_rows": len(unmatched),
    }
    with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=2)[:4000])


def existing_slugs_inverse(slugs, ref):
    for slug, r in slugs.items():
        if r == ref:
            return slug
    return None


if __name__ == "__main__":
    main()
