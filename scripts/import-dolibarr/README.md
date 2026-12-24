# Dolibarr dump import scripts

Imports **every** product from a Dolibarr MySQL dump (`llx_product`)
into `storefront_product_view`, following the import-cbm / import-sopal
precedent. Pictures and rich descriptions come from the supplier
scrape folders in `../nobili-scrapping` (`sopal_catalogue`,
`cbm_catalogue`, `nobili_catalogue`, `sanindusa_catalogue`), matched
by supplier code in the Dolibarr label, plus the previous
import-cbm/import-sopal manifests. Products without a folder match
are still imported (dump label/description, no picture).

Conventions (same as the previous importers):

- De-duplication key is the Dolibarr internal `ref` (= target `ref`).
  Existing rows keep slug, category, brand (fill-if-empty),
  picture/description (fill-if-empty) and publication state; prices,
  VAT and stock refresh from the dump — unless the dump price is
  missing (266 products in the 2026-12-15 dump), then existing prices
  are kept.
- Money: `price_minor` and `price_ht_minor` = HT millimes,
  `sale_price_ttc_minor` = TTC millimes, `vat_rate` = Dolibarr TVA.
- New rows are `PENDING_APPROVAL`, `published = false`,
  `submitted_by = system:dolibarr-import`.

## 1. Snapshot the current target (for slug/reconciliation)

```bash
docker compose exec -T database psql -U app -d app -At -F $'\t' \
  -c "SELECT slug, ref FROM storefront_product_view ORDER BY ref, slug;" \
  > scripts/import-dolibarr/out/target-snapshot.tsv
```

## 2. Build the manifest (no DB writes)

```bash
python3 scripts/import-dolibarr/match.py
# -> out/manifest.json, out/summary.json, out/unmatched.csv, out/review.csv
```

Env overrides: `DOLIBARR_SQL`, `SOPAL_CATALOGUE_DIR`, `CBM_CATALOGUE_DIR`,
`NOBILI_CATALOGUE_DIR`, `SANINDUSA_CATALOGUE_DIR`.

## 3. Backup, then copy pictures

```bash
make db-backup
python3 scripts/import-dolibarr/copy-images.py
```

## 4. Dry run, then import

```bash
docker compose exec -T -e IMPORT_JSON=/app/scripts/import-dolibarr/out/manifest.json \
  -e DRY_RUN=1 app php scripts/import-dolibarr/import.php

docker compose exec -T -e IMPORT_JSON=/app/scripts/import-dolibarr/out/manifest.json \
  -e IMPORT_ACTOR=system:dolibarr-import -e IMPORT_BATCH_SIZE=200 \
  app php scripts/import-dolibarr/import.php
```

## 5. Pictures for products still without one (optional)

```bash
python3 scripts/import-dolibarr/find-pictures.py           # dry-run report (out/picture-report.json)
python3 scripts/import-dolibarr/find-pictures.py --apply   # copy images + update DB (fill-empty only)
```

Matches remaining pending products against the marque folders by
split supplier codes, fournisseur references, EAN, and conservative
name fuzzy (supplier brand must appear in the label). No confident
match -> skipped, no picture assigned.

Extra picture/fiche passes for products still without a picture
(all dry-run by default, `--apply` to copy files + update DB,
fill-empty only):

```bash
python3 scripts/import-dolibarr/add-fiche-pdfs.py --apply        # folder documents -> downloads
python3 scripts/import-dolibarr/scrap-scps-pictures.py --apply   # SCPS.tn Store API catalogue
python3 scripts/import-dolibarr/scrap-marques.py --apply         # EJIM.tn (name fuzzy) + TEKA/Strohm (by ref, PDF fiche)
```

## 6. Verification

```sql
SELECT count(*) FROM storefront_product_view;                       -- before + inserts
SELECT count(*) FROM storefront_product_view
 WHERE submitted_by = 'system:dolibarr-import' AND NOT published;   -- new pending rows
SELECT count(*) FROM storefront_product_view WHERE published;        -- unchanged by import
SELECT category_slug, count(*) FROM storefront_product_view
 WHERE submitted_by = 'system:dolibarr-import' GROUP BY 1 ORDER BY 2 DESC;
```

Every manifest `ref` must exist in `storefront_product_view.ref`
after the import (compare `out/manifest.json` refs with a fresh
export of `ref` from the DB).
