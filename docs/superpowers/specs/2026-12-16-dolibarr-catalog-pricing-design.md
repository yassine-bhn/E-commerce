# Dolibarr Catalog Import and Backend-Canonical Pricing

Date: 2026-12-16
Status: awaiting approval
Approach: A — backend computes TTC on read; HT + VAT are the only stored price inputs

## Goal

Make the Symfony backend the single source of truth for the full storefront catalog and its pricing:

- Store each product's HT price and VAT rate; only the backend computes TTC.
- Upsert all 4,255 products from the Dolibarr dump (`llx_product`) by `ref`, preserving existing matched rows' assets and content and creating missing rows with neutral defaults.
- Publish every imported product immediately (`APPROVED`, `published = true`), including the 266 zero-priced products and the 3,687 uncategorized products.
- Show zero-priced products as “Prix sur demande” and reject purchasing them in the backend quote/order flows.
- Expose uncategorized products through a visible fifth storefront category, “Non classés”.
- Remove the current WIP that derives or accepts a client-supplied TTC value.

## Confirmed source facts and decisions

- Source dump: `mysqldump_zidane_energie_16.0.1_202612151419.sql`. All 4,255 `llx_product` rows have `tosell = 1`; 266 have zero/null price; VAT is 4,225 rows at 19%, 29 at 7%, 1 at 0%.
- `llx_product.price` is treated as HT and `llx_product.tva_tx` as the VAT percentage, despite 4,254 rows declaring `price_base_type = 'TTC'`. The stored TTC value in the dump is ignored.
- Existing storefront state has 366 rows covering 364 unique refs; all 366 refs exist in the dump. Two refs are duplicated: `000909` (`0957a00`, `1957a00`) and `001060` (`0956a00`, `1956a00`). Both image files exist for each duplicate.
- For all 4,255 rows, including existing matches, the dump classification is canonical. Current counts plan: Plomberie 307, Chaufferie 2, Piscines 259, Non classés 3,687, Électricité 0.
- Dolibarr category mapping:
  - `Plomberie` → `plomberie`
  - `Chauffage` → `chaufferie`
  - `Fluide` / `LES PISCINES` → `pisines` (strip the `Fluide` and redundant `LES PISCINES` wrapper levels for the storefront tree)
  - `LES CLIMATISEURS` is empty and maps to no storefront category.
  - Unlinked products and products under unmapped top levels → `non-classes`.
- Multi-linked products (10 in the dump, all within one top tree) take the lowest-id linked leaf.
- Duplicate existing rows are collapsed to one row per ref. Keep the lexicographically lowest slug (`0957a00` for `000909`, `0956a00` for `001060`).
- Matched existing rows keep `id`, `slug`, images/additional images, brand, supplier reference, description, stock label/quantity, rating/reviews, flags, specs, variants, and attributes. Their HT price, VAT rate, category/subcategory, approval status and publication are updated from the dump.
- New rows use a placeholder image, brand `Zidane Énergie`, description from the dump or label-based when empty, stock `order` (“Sur commande”) with null quantity, neutral defaults (rating/reviews 0, flags false, empty material/dims/variants, TND, no old price), `submitted_by = system:dolibarr-import`, approved and published.
- Zero-priced products stay visible; public `price` is numeric `0` with `priceOnRequest = true`, so existing consumers keep a numeric field.

## Current behavior and problems

- Storefront pricing is inconsistent: 238 existing SOPAL rows have `vat_rate = 19.00` and `sale_price_ttc_minor`; 128 CBM rows have neither. Existing prices diverge from the dump for 166 matched rows.
- The WIP admin path accepts `salePriceTtc` from the client, derives it in `AdminProductController`, stores it in `sale_price_ttc_minor`, and `ProductSheet.tsx` re-derives and submits it. This makes a client-supplied derived value steer the displayed price.
- The public product query does not select `vat_rate` today, while `StorefrontProductView::toApi()` tries to use it; the WIP display falls back to `sale_price_ttc_minor` when set.
- `StorefrontQuoteService` prices from raw `price_minor` (HT) with no TTC conversion and no zero-price rejection.
- `CategoryStrip` and `visibleStorefrontCategories` hardcode exactly four visible category slugs.
- The storefront is missing 3,889 dump products and has duplicate rows for two refs.

## Design

### 1. Canonical pricing model

Stored price inputs on `storefront_product_view`:

- `price_minor` — non-negative integer millimes, always HT (base price).
- `vat_rate` — nullable `NUMERIC(5,2)` percentage (0–100). Required by admin validation whenever the HT price is greater than zero. The importer writes every dump row's VAT rate.
- Old price, variant prices, and headroom/option prices are also HT minor units. Every customer-facing projection converts them with the same calculator.

One shared domain calculator, `App\Shared\Domain\Pricing\PriceCalculator` (in `Shared\Domain` so both the Catalog read/write side and Shared quote/order services can use it without violating the domain dependency rule):

- `ttcMinor(int $priceHtMinor, ?string $vatRate): int`
  - Returns `0` when `$priceHtMinor <= 0`.
  - Parses the VAT percentage as hundredths of a percent (e.g. `19.00` → `1900`) and computes with integer arithmetic:
    `priceHtMinor + intdiv(priceHtMinor * vatHundredths + 5000, 10000)`
  - This is `HT + round(HT × VAT / 100)` with half-up rounding, avoiding float rounding drift.
  - A null VAT rate is treated as 0% on read for pre-import safety; admin writes enforce a rate for paid products.
- `isPriceOnRequest(int $priceHtMinor): bool` — true when `priceHtMinor <= 0`.

Examples:

- Ref `000002`: `price_minor = 49649` (49.649 DT HT), VAT 19% → VAT 9.433 DT → TTC `59082` millimes (59.082 DT).
- Ref `002236`: `price_minor = 0` → `priceOnRequest = true`, public `price = 0`.

### 2. Schema and migration

Add `migrations/Version20261216000000.php`:

- `ALTER TABLE storefront_product_view DROP COLUMN sale_price_ttc_minor`.
- Add a check constraint (if not already enforced) that `vat_rate IS NULL OR (vat_rate >= 0 AND vat_rate <= 100)`.
- Keep `Version20261106000000.php` unchanged as an applied migration. Its `down()` restores nullable pricing columns; the new migration's `down()` re-adds nullable `sale_price_ttc_minor` for rollback only.

No new table or column is needed for category exposure. The existing `storefront_category` schema already has `subcategories`, `hidden`, `approval_status`, `sort_order`, and `parent_slug`.

### 3. Backend pricing boundaries

#### Read model and public API

`StorefrontProductView`:

- Remove `salePriceTtc` from the constructor/hydration.
- Replace `displayPriceMinor()` with `PriceCalculator` usage:
  - `priceTtcMinor()` returns computed TTC base price (0 on request).
  - `isPriceOnRequest()` returns `priceMinor <= 0`.
  - Public old price and variant prices are converted through the calculator with the product's VAT rate.
- Public `toApi()` contract:
  - Existing fields remain.
  - `price` = computed TTC minor, or `0` for price-on-request.
  - `oldPrice` = computed TTC minor or `null` (forced to `null` when price-on-request).
  - `variants[].price` = computed TTC minor.
  - New `priceOnRequest: boolean`.
  - No VAT rate or stored TTC exposed publicly.

Public repository (`StorefrontProductRepository`):

- Include `vat_rate` in the selected columns.
- Remove `sale_price_ttc_minor` from admin select.
- Public `priceMin`/`priceMax` filters and `price_asc`/`price_desc` sorting operate on backend-computed TTC, using one SQL expression constant in the repository:
  `price_minor + ROUND(price_minor * COALESCE(vat_rate, 0) / 100)::int`
  (kept in parity with `PriceCalculator`, covered by tests for all VAT rates and rounding cases).

#### Admin payload and write path

`toAdminApi()` must not inherit public TTC-converted price fields for editable inputs. It returns explicit admin fields:

- `price` = stored HT base price minor (editable).
- `oldPrice` = stored HT old price minor or `null` (editable).
- `variants[].price` = stored HT variant price minor (editable).
- `vatRate` = number or `null`.
- `priceTtc` = backend-computed TTC base price minor (read-only for back-office display).
- `priceOnRequest` = boolean.
- Remove `salePriceTtc` entirely from admin payloads and frontend admin types.

Write path:

- `ProductDraft` removes `salePriceTtcMinor`; keeps `vatRate` (string decimal or null).
- `AdminProductController::draft()`:
  - If the request body contains the `salePriceTtc` key at all (even null/blank), return HTTP 422 with a clear message that TTC is computed server-side and must not be submitted.
  - Validate `vatRate` when present as a decimal percentage with at most 2 decimals in `[0, 100]`.
  - Require a valid `vatRate` whenever the effective HT price (base price or lowest variant) is greater than 0.
  - Allow a zero HT price with no VAT rate; such a product is price-on-request.
- `DbalAdminProductStore` stops writing `sale_price_ttc_minor`; only writes `price_minor` (HT) and `vat_rate`.
- `AdminProductFinder` removes `sale_price_ttc_minor` from its select; admin list sorting can keep using stored HT `price_minor`. Admin display exposes both HT and backend-computed `priceTtc`.

#### Quote and order flows

- `StorefrontProductSnapshot` carries HT base price, VAT rate, and HT variants (not a pre-converted TTC value), so the quote service remains the single pricing step for carts/orders.
- `DbalStorefrontCatalogPort` maps raw stored HT fields and VAT rate into the snapshot.
- `StorefrontQuoteService`:
  - Resolves the HT unit price (base or selected variant).
  - If the resolved HT unit price is `<= 0`, throws a dedicated `PriceOnRequestException` (subclass of the existing invalid-argument path with a stable message/code), and quote/order controllers return HTTP 422 with a clear error such as `Ce produit est disponible uniquement sur demande.`
  - Computes the TTC unit price with `PriceCalculator` for the product VAT rate, then multiplies by quantity for the line total. Subtotal, promo discount, delivery and total are all TTC minor units, matching the storefront display and admin `priceTtc`.
  - Order placement consumes the same quote result; stored order lines/totals are TTC and unchanged in structure.
- `CartLinePricer` inherits the same guard and TTC pricing.
- Existing stock checks and price-change protection remain; price-on-request rejection happens before stock/pricing arithmetic.

#### Search index projection

`StorefrontProductSearchIndexer` stays pricing-sensitive-free: no `vat_rate`, `vatRate`, or `salePriceTtc` keys are indexed. Its `price_minor` and `old_price_minor` document values are computed public TTC values (same SQL expression in its SELECT), and the existing filterable/sortable attribute lists and key set stay unchanged. As a result search price filtering/sorting matches the storefront display.

### 4. Dolibarr import pipeline

#### Dump reader

Add an infrastructure parser, `DolibarrDumpReader`, invoked by a Symfony console command:

- Reads the dump file path passed as an argument. No hardcoded user/Downloads path.
- Parses only `llx_product`, `llx_categorie`, and `llx_categorie_product` INSERT data (using column order from their dump table definitions) and handles MySQL string escapes, quoted values, `NULL`, and multi-row inserts.
- Streams input so the dump size does not need to fit in memory; the extracted rows are small (4,255 products, 137 categories, 590 links).
- A parser unit test covers quoted commas/parentheses, escaped quotes, `NULL`, and multi-row statements.

#### Console command

`app:storefront:import-dolibarr <dump.sql> [--dry-run] [--skip-reindex]`

Dry-run prints a plan without writes:

- Parsed product count (expect 4,255), category counts, zero-price count.
- Existing matched refs, missing refs, duplicates to collapse, category assignment counts, and sample computed TTC values.
- Fails non-zero if the dump contains no parsable products or malformed category links.

Apply run, in one DB transaction:

1. **Ensure storefront categories and trees**
   - Keep the existing four roots (`plomberie`, `chaufferie`, `pisines`, `electricite`).
   - Merge Dolibarr mapped category subtrees into each mapped root's `subcategories` JSON, stripping top mapped levels; for `pisines` also strip the `Fluide` and `LES PISCINES` wrapper levels. Preserve existing storefront tree nodes and append missing Dolibarr nodes without duplicate sibling labels, respecting the existing tree depth limits.
   - Ensure `non-classes` exists as a visible top-level category: label `Non classés`, `subcategories = []`, `quote_eligible = false`, `hidden = false`, `approval_status = 'APPROVED'`, appended after the existing categories in `sort_order`.
2. **Collapse duplicate existing rows**
   - Group existing rows by `ref`; for refs with multiple rows keep the lexicographically lowest slug and delete the others (`000909` → keep `0957a00`; `001060` → keep `0956a00`). No dependent FK blocks exist for product slugs; order lines keep their historical snapshots.
3. **Upsert all dump products by `ref`**
   - Existing ref match: preserve the columns listed in the decisions above; update `price_minor` from dump price parsed to millimes, `vat_rate`, `category_slug`/`subcategory` from dump classification, `approval_status = 'APPROVED'`, and `published = true`.
   - New ref: create UUIDv7 id, deterministic slug derived from the normalized ref (e.g. `ref-<lowercase-ref>`) with collision suffixing (`-2`, `-3`, …), placeholder image, defaults listed above, dump price/VAT, classification, `APPROVED`, `published = true`.
   - Category resolution per product: map linked Dolibarr categories to their top trees. If none map to a storefront root, assign `non-classes` and subcategory `Non classés`. If mapped, choose the deepest linked leaf in that tree (tie-break lowest category id) and use its label after stripping mapped wrapper levels as `subcategory`.
4. **Verify before commit**
   - Count rows affected and final catalog distribution; assert no duplicate refs remain and all dump refs are present. The current database must end with exactly 4,255 products. Refs present in the DB but absent from the dump are reported, not deleted.
5. **Post-commit search reindex**
   - Unless `--skip-reindex` is passed, rebuild Meilisearch with the existing indexer (`4,255` visible products expected). Reindex failure after a committed import exits non-zero with a clear message; re-running `app:storefront:index-search` recovers without re-importing.

The command is idempotent: re-running updates the same rows, does not create duplicates, and converges to the same prices, categories, trees, and counts. Take a PostgreSQL backup (`pg_dump`) before the live import because existing prices/categories are overwritten and duplicate rows are deleted.

### 5. Storefront frontend changes

Preserve all unrelated WIP (auth/login, rate-limit, e2e/Playwright configuration, tooling files) and only remove/change the pricing and category pieces described here.

#### API types and normalize layer

- `Product` gains `priceOnRequest: boolean`; `price` is backend TTC or `0`.
- `AdminProduct` / admin request payloads remove `salePriceTtc`; add/keep HT `price`, `oldPrice`, HT `variants[].price`, `vatRate`, and read-only `priceTtc`/`priceOnRequest`.
- Normalization passes `priceOnRequest` through; defaults false only for malformed legacy fixtures if needed.

#### Product and cart UI

- `ProductCard`:
  - If `priceOnRequest`, show “Prix sur demande” (with Arabic equivalent in RTL) instead of `formatDT(price) + TTC`, hide old-price/discount display, and disable add-to-cart with accessible labeling.
  - Paid products keep the TTC label and the backend-provided TTC price.
- Product detail route (`produit.$slug.tsx`):
  - Show “Prix sur demande” in place of numeric price/old price/variant prices when on request.
  - Disable add-to-cart for price-on-request; do not build a 0 DT WhatsApp message or headrest price arithmetic for such products.
  - For paid products, variant prices/headrest add-on remain in the existing frontend flow using backend TTC values; keep quote/order as final authority.
- Header search results, mini-cart, cart drawer, checkout summary:
  - Price-on-request items display the request label rather than 0 DT and cannot be added through the UI.
  - Any stale locally persisted cart line for a price-on-request product shows a clear unavailable/request state; checkout remains blocked by the backend 422 and the UI surfaces the server message.
- All new or changed customer strings are added in French and Arabic, and both LTR and RTL layouts are checked.

#### Admin product sheet and list

- `ProductSheet.tsx`:
  - Remove `salePriceTtc` state/field, the `useEffect` that derives TTC from price and VAT, and the `salePriceTtc` request property.
  - Label the base/variant inputs as HT (`Prix HT (DT)`), keep `TVA (%)`, and clarify that a 0 price means price-on-request.
  - Display backend `priceTtc` as a read-only computed value for saved products (no client-side TTC calculation submitted or persisted).
  - Let the backend 422 error for stale `salePriceTtc` submissions surface clearly during rollout.
- Admin product list/table shows the backend `priceTtc` (and HT if both are shown); update any admin type imports accordingly.

#### Category strip and navigation

- Add `non-classes` to `STOREFRONT_CATEGORY_SLUGS` and `fallbackStorefrontCategories` (`Non classés`), ordered after the four existing categories.
- `CategoryStrip` allows five visible categories, removes the four-item cap, and adapts the tile grid so five entries fit cleanly (`grid-cols-2 sm:grid-cols-3 lg:grid-cols-5` or equivalent existing responsive pattern). Add a styling entry/icon for `non-classes` using the existing icon system (`Tag`).
- Mega menu for `non-classes` has no sublist; “Tout voir — Non classés” navigates to `/boutique/non-classes`. Existing category pages already load categories from the reference API and list by `category` query parameter.
- Add FR/AR copy for the “Non classés” label and “Prix sur demande” UI strings; verify the fifth tile in RTL and mobile layouts. Header search and mobile category lists consume the same `visibleStorefrontCategories` list and therefore include the fifth category automatically.

### 6. Verification

#### Backend tests

- Unit `PriceCalculator`: 19%/7%/0% rates, 49.649 DT × 19% = 59.082 DT, half-up rounding boundaries, zero price, null VAT fallback, decimal VAT hundredths.
- Unit `StorefrontProductView`: public TTC price/oldPrice/variants, `priceOnRequest` flag and `price = 0`, no public VAT/TTC-stored leak; admin HT fields plus computed `priceTtc`; removal of `salePriceTtc` from payloads.
- Functional admin product create/update: rejects `salePriceTtc` key with 422, requires VAT for price > 0, validates 0–100 with ≤2 decimals, accepts 0 price as price-on-request, persists HT + VAT only.
- Quote/order tests: per-unit TTC subtotal and totals consistent with public display; base zero price and zero variant price both rejected with 422; paid orders unchanged.
- Parser/importer tests with a small fixture dump: parsing escapes; category mapping and tree merging/depth stripping; multi-linked tie-break; duplicate collapse; matched-row preservation vs new-row defaults; idempotent rerun; dry-run writes nothing.
- Update existing pricing/projection tests for the dropped `sale_price_ttc_minor` column, computed index price, and unchanged search settings/key set (still no VAT/sale-TTC keys). Run architecture/migration guard tests.

#### Frontend checks

- `tsc --noEmit`, ESLint on changed files, and production build.
- Playwright (existing WIP e2e setup) checks:
  - Five category tiles visible on desktop and responsive layouts, including Non classés and its listing page.
  - Price-on-request card/detail show the request label and disabled add-to-cart; paid cards still show TTC.
  - Admin product sheet has no TTC sale input; a save request contains only HT price + VAT (captured request body), and computed TTC is displayed from the response.
  - FR and AR RTL views for the price-on-request and Non classés UI.

#### Real-data verification after implementation

1. Run migration, dry-run import, review report, backup, then apply import and `app:storefront:index-search`.
2. SQL audit: 4,255 products; category counts 307 / 2 / 259 / 3,687 / 0; 266 zero-price products; no duplicate refs; no null `vat_rate` on price > 0; all imported rows `APPROVED` + `published = true`; category tree has no mapped wrapper levels and respects UI depth; two duplicate refs collapsed to `0957a00` / `0956a00`.
3. Spot-check API and DB samples: `000002` → `price_minor = 49649`, `vat_rate = 19.00`, public `price = 59082`; `002236` → `price = 0`, `priceOnRequest = true`; a preserved existing product still has its image/description/brand/specs; a new product has placeholder image, `order` stock, and brand `Zidane Énergie`.
4. Verify Meilisearch contains 4,255 indexed products and price filter/sort uses TTC values; verify quote/order endpoint rejects a zero-priced slug with 422.
5. Browser smoke in FR and AR at desktop/mobile widths: category tiles, non-classes listing, price-on-request card/detail, cart behavior, admin edit form.

### 7. Operational sequence and compatibility

1. Deploy/run new migration (`sale_price_ttc_minor` dropped, VAT constraint added).
2. Deploy backend pricing/API/controller/importer code and matching frontend changes together so the admin sheet stops sending `salePriceTtc`.
3. Run importer dry-run, then backup and apply importer; run search reindex.
4. Before import, existing rows with null VAT display via 0% fallback until the importer backfills them; the import is expected immediately after migration in the same rollout.
5. Public API change is additive (`priceOnRequest`); public `price` remains numeric and now consistently means backend-computed TTC. The breaking removal is the WIP `salePriceTtc` admin field, synchronized with the frontend release.

## Scope exclusions

- No new admin import UI or upload endpoint; import is a console command.
- No Dolibarr write-back or export; dump is the source artifact.
- No product image migration/download; new products use the placeholder image.
- No real checkout, payment, or message delivery behavior changes.
- No deletion of unrelated catalog products not present in the dump.
- No stored TTC column or database-generated price column.
- No frontend test-runner or framework addition.
- Unrelated auth, login, rate-limit, e2e infrastructure, and tooling WIP stay untouched.
