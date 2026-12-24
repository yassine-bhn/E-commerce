# Dolibarr Catalog Import and Backend-Canonical Pricing — Implementation Plan

**Date:** 2026-12-16  
**Status:** ready for implementation  
**Approach:** A — backend computes TTC on read; HT + VAT are the only stored price inputs  

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task.

---

## Overview

This plan implements the Dolibarr catalog import and backend canonical pricing changes across both the Symfony backend and Next.js storefront. The core policy is:

- **Backend** is the single source of truth: store `price_minor` (HT, integer millimes) and `vat_rate` (nullable NUMERIC(5,2)%). The backend computes TTC on every read via `PriceCalculator`. The frontend never derives or submits a separate TTC value.
- **Frontend** receives computed TTC from the backend (`price` field in API responses), plus a `priceOnRequest` boolean. Zero-priced products display "Prix sur demande" and are rejected from cart/checkout with HTTP 422.
- **Import** upserts all 4,255 Dolibarr dump products by `ref`, maps categories, and publishes everything immediately.

---

## 1. Backend: Canonical Pricing Model

### 1.1 New class: `App\Shared\Domain\Pricing\PriceCalculator`

- **`ttcMinor(int $priceHtMinor, ?string $vatRate): int`**
  - Returns `0` when `$priceHtMinor <= 0`.
  - Parses VAT percentage as hundredths (e.g. `19.00` → `1900`).
  - Computes: `priceHtMinor + intdiv(priceHtMinor * vatHundredths + 5000, 10000)` — HT + round(HT × VAT / 100) with half-up rounding.
  - A null VAT rate is treated as 0% on read for pre-import safety; admin writes enforce a rate for paid products.
- **`isPriceOnRequest(int $priceHtMinor): bool`** — true when `priceHtMinor <= 0`.

**File:** `src/Shared/Domain/Pricing/PriceCalculator.php` (create new)

### 1.2 Schema and migration: `migrations/Version20261216000000.php`

- `ALTER TABLE storefront_product_view DROP COLUMN sale_price_ttc_minor;`
- Add a check constraint: `vat_rate IS NULL OR (vat_rate >= 0 AND vat_rate <= 100)`. (If the constraint already exists from a previous migration, it must not throw; use `IF NOT EXISTS` equivalent or guard in PHP.)
- Keep `Version20261106000000.php` unchanged as already applied. Its `down()` restores nullable pricing columns; the new migration's `down()` re-adds nullable `sale_price_ttc_minor` for rollback only.

**File:** `migrations/Version20261216000000.php` (create new)

### 1.3 Read model and public API: `StorefrontProductView`

- Remove `salePriceTtc` from the constructor/hydration.
- Replace `displayPriceMinor()` with `PriceCalculator` usage:
  - `priceTtcMinor()` returns computed TTC base price (0 on request).
  - `isPriceOnRequest()` returns `priceMinor <= 0`.
- **Public `toApi()` contract:**
  - Existing fields remain.
  - `price` = computed TTC minor, or `0` for price-on-request.
  - `oldPrice` = computed TTC minor or `null` (forced to `null` when price-on-request).
  - `variants[].price` = computed TTC minor.
  - New `priceOnRequest: boolean`.
  - No VAT rate or stored TTC exposed publicly.

### 1.4 Public repository: `StorefrontProductRepository`

- Include `vat_rate` in the selected columns.
- Remove `sale_price_ttc_minor` from `ADMIN_SELECT`.
- **Public `priceMin`/`priceMax` filters and `price_asc`/`price_desc` sorting** operate on backend-computed TTC, using one SQL expression constant:
  `price_minor + ROUND(price_minor * COALESCE(vat_rate, 0) / 100)::int`
  (kept in parity with `PriceCalculator`, covered by tests for all VAT rates and rounding cases).

### 1.5 Admin payload and write path

- **`toAdminApi()`** must not inherit public TTC-converted price fields for editable inputs. It returns explicit admin fields:
  - `price` = stored HT base price minor (editable).
  - `oldPrice` = stored HT old price minor or `null` (editable).
  - `variants[].price` = stored HT variant price minor (editable).
  - `vatRate` = number or `null`.
  - `priceTtc` = backend-computed TTC base price minor (read-only for back-office display).
  - `priceOnRequest` = boolean.
  - Remove `salePriceTtc` entirely from admin payloads and frontend admin types.

**Write path:**

- **`ProductDraft`** removes `salePriceTtcMinor`; keeps `vatRate` (string decimal or null).
- **`AdminProductController::draft()`:**
  - If the request body contains the `salePriceTtc` key at all (even null/blank), return HTTP 422 with a clear message that TTC is computed server-side and must not be submitted.
  - Validate `vatRate` when present as a decimal percentage with at most 2 decimals in `[0, 100]`.
  - Require a valid `vatRate` whenever the effective HT price (base price or lowest variant) is greater than 0.
  - Allow a zero HT price with no VAT rate; such a product is price-on-request.
- **`DbalAdminProductStore`** stops writing `sale_price_ttc_minor`; only writes `price_minor` (HT) and `vat_rate`.
- **`AdminProductFinder`** removes `sale_price_ttc_minor` from its select; admin list sorting can keep using stored HT `price_minor`. Admin display exposes both HT and backend-computed `priceTtc`.

### 1.6 Quote and order flows

- **`StorefrontProductSnapshot`** carries HT base price, VAT rate, and HT variants (not a pre-converted TTC value), so the quote service remains the single pricing step for carts/orders.
- **`DbalStorefrontCatalogPort`** maps raw stored HT fields and VAT rate into the snapshot.
- **`StorefrontQuoteService`:**
  - Resolves the HT unit price (base or selected variant).
  - If the resolved HT unit price is `<= 0`, throws a dedicated `PriceOnRequestException` (subclass of the existing invalid-argument path with a stable message/code), and quote/order controllers return HTTP 422 with a clear error such as `Ce produit est disponible uniquement sur demande.`
  - Computes the TTC unit price with `PriceCalculator` for the product VAT rate, then multiplies by quantity for the line total. Subtotal, promo discount, delivery and total are all TTC minor units, matching the storefront display and admin `priceTtc`.
  - Order placement consumes the same quote result; stored order lines/totals are TTC and unchanged in structure.
- **`CartLinePricer`** inherits the same guard and TTC pricing.
- Existing stock checks and price-change protection remain; price-on-request rejection happens before stock/pricing arithmetic.

### 1.7 Search index projection

`StorefrontProductSearchIndexer` stays pricing-sensitive-free: no `vat_rate`, `vatRate`, or `salePriceTtc` keys are indexed. Its `price_minor` and `old_price_minor` document values are computed public TTC values (same SQL expression in its SELECT), and the existing filterable/sortable attribute lists and key set stay unchanged. As a result search price filtering/sorting matches the storefront display.

---

## 2. Dolibarr Import Pipeline

### 2.1 `DolibarrDumpReader`

- Reads the dump file path passed as an argument. No hardcoded user/Downloads path.
- Parses only `llx_product`, `llx_categorie`, and `llx_categorie_product` INSERT data (using column order from their dump table definitions) and handles MySQL string escapes, quoted values, `NULL`, and multi-row inserts.
- Streams input so the dump size does not need to fit in memory; the extracted rows are small (4,255 products, 137 categories, 590 links).
- A parser unit test covers quoted commas/parentheses, escaped quotes, `NULL`, and multi-row statements.

**File:** `src/Catalog/Infrastructure/ReadModel/DolibarrDumpReader.php` (create new)

### 2.2 Console command: `app:storefront:import-dolibarr <dump.sql> [--dry-run] [--skip-reindex]`

**Dry-run** prints a plan without writes:
- Parsed product count (expect 4,255), category counts, zero-price count.
- Existing matched refs, missing refs, duplicates to collapse, category assignment counts, and sample computed TTC values.
- Fails non-zero if the dump contains no parsable products or malformed category links.

**Apply run**, in one DB transaction:

1. **Ensure storefront categories and trees**
   - Keep the existing four roots (`plomberie`, `chaufferie`, `pisines`, `electricite`).
   - Merge Dolibarr mapped category subtrees into each mapped root's `subcategories` JSON, stripping top mapped levels; for `pisines` also strip the `Fluide` and `LES PISCINES` wrapper levels. Preserve existing storefront tree nodes and append missing Dolibarr nodes without duplicate sibling labels, respecting the existing tree depth limits.
   - Ensure `non-classes` exists as a visible top-level category: label `Non classés`, `subcategories = []`, `quote_eligible = false`, `hidden = false`, `approval_status = 'APPROVED'`, appended after the existing categories in `sort_order`.

2. **Collapse duplicate existing rows**
   - Group existing rows by `ref`; for refs with multiple rows keep the lexicographically lowest slug and delete the others (`000909` → keep `0957a00`; `001060` → keep `0956a00`). No dependent FK blocks exist for product slugs; order lines keep their historical snapshots.

3. **Upsert all dump products by `ref`**
   - **Existing ref match:** preserve the columns listed in the decisions above; update `price_minor` from dump price parsed to millimes, `vat_rate`, `category_slug`/`subcategory` from dump classification, `approval_status = 'APPROVED'`, and `published = true`.
   - **New ref:** create UUIDv7 id, deterministic slug derived from the normalized ref (e.g. `ref-<lowercase-ref>`) with collision suffixing (`-2`, `-3`, …), placeholder image, defaults listed above, dump price/VAT, classification, `APPROVED`, `published = true`.
   - **Category resolution per product:** map linked Dolibarr categories to their top trees. If none map to a storefront root, assign `non-classes` and subcategory `Non classés`. If mapped, choose the deepest linked leaf in that tree (tie-break lowest category id) and use its label after stripping mapped wrapper levels as `subcategory`.

4. **Verify before commit**
   - Count rows affected and final catalog distribution; assert no duplicate refs remain and all dump refs are present. The current database must end with exactly 4,255 products. Refs present in the DB but absent from the dump are reported, not deleted.

5. **Post-commit search reindex**
   - Unless `--skip-reindex` is passed, rebuild Meilisearch with the existing indexer (`4,255` visible products expected). Reindex failure after a committed import exits non-zero with a clear message; re-running `app:storefront:index-search` recovers without re-importing.

The command is idempotent: re-running updates the same rows, does not create duplicates, and converges to the same prices, categories, trees, and counts. Take a PostgreSQL backup (`pg_dump`) before the live import because existing prices/categories are overwritten and duplicate rows are deleted.

**File:** `src/Catalog/Application/Command/ImportDolibarrCommand.php` (create new)  
**File:** `src/Catalog/Application/CommandHandler/ImportDolibarrCommandHandler.php` (create new)  
**File:** `src/Catalog/Infrastructure/ReadModel/DolibarrDumpReader.php` (create new)

---

## 3. Backend API and Controller Changes

### 3.1 `AdminProductController::draft()` — reject `salePriceTtc`

Remove acceptance of client-supplied TTC. If the body contains `salePriceTtc` at all, return 422.

### 3.2 `ProductDraft` DTO — drop `salePriceTtcMinor`

Keep only `priceMinor` (HT), `oldPriceMinor` (HT), `vatRate`.

### 3.3 `DbalAdminProductStore` — stop writing `sale_price_ttc_minor`

Only writes `price_minor` and `vat_rate`.

### 3.4 `StorefrontProductView::toApi()` — rebuild public contract

- `price` = computed TTC minor (`PriceCalculator::ttcMinor($this->priceMinor, $this->vatRate)`) or `0` if `isPriceOnRequest`.
- `oldPrice` = computed TTC minor or `null` (forced `null` when `isPriceOnRequest`).
- `variants[].price` = computed TTC minor via calculator.
- `priceOnRequest` = `isPriceOnRequest($this->priceMinor)`.
- No `vat_rate` or `sale_price_ttc_minor` in public output.

### 3.5 `StorefrontProductRepository` — include `vat_rate`, remove `sale_price_ttc_minor` from selects

- Add `vat_rate` to COLUMN constants.
- Remove `sale_price_ttc_minor` from ADMIN_SELECT.
- Price filter/sort SQL uses `price_minor + ROUND(price_minor * COALESCE(vat_rate, 0) / 100)::int`.

### 3.5 `AdminProductFinder` — remove `sale_price_ttc_minor` from select

Admin list can keep sorting on stored HT `price_minor`; display shows both HT and computed `priceTtc`.

---

## 4. Frontend Changes

### 4.1 API types: `src/lib/api/types.ts`

- **`ProductApi`** gains `priceOnRequest: boolean`; `price` is backend TTC or `0`.
- **`AdminProduct`** / admin request payloads remove `salePriceTtc`; add/keep HT `price`, `oldPrice`, HT `variants[].price`, `vatRate`, and read-only `priceTtc`/`priceOnRequest`.
- Normalization passes `priceOnRequest` through; defaults false only for malformed legacy fixtures if needed.

### 4.2 `src/data/catalog.ts` — fifth category and strings

- Add `priceOnRequest: boolean` to the `Product` interface.
- **`STOREFRONT_CATEGORY_SLUGS`** gains `"non-classes"` as the fifth entry, ordered after `electricite`.
- **`fallbackStorefrontCategories`** gains `{ slug: "non-classes", label: "Non classés", subs: [] }`.
- **`visibleStorefrontCategories`** allows five visible categories, removes the four-item cap, and adapts the tile grid so five entries fit cleanly (`grid-cols-2 sm:grid-cols-3 lg:grid-cols-5` or equivalent existing responsive pattern). Add a styling entry/icon for `non-classes` using the existing icon system (`Tag`).
- FR/AR copy for the “Non classés” label and “Prix sur demande” UI strings.
- Verify the fifth tile in RTL and mobile layouts. Header search and mobile category lists consume the same `visibleStorefrontCategories` list and therefore include the fifth category automatically.

### 4.3 `CategoryStrip.tsx` — allow five visible categories

- Remove the four-item cap (`MAX_CATEGORIES = 4` → allow 5).
- Update tile grid to `grid-cols-2 sm:grid-cols-3 lg:grid-cols-5`.
- Add `non-classes` to `ALLOWED_CATEGORIES`.
- Mega menu for `non-classes` has no sublist; “Tout voir — Non classés” navigates to `/boutique/non-classes`.
- Add FR/AR copy for the “Non classés” label and “Prix sur demande” UI strings; verify the fifth tile in RTL and mobile layouts.

### 4.4 `ProductCard.tsx` — price-on-request handling

- If `priceOnRequest`, show “Prix sur demande” (with Arabic equivalent in RTL) instead of `formatDT(price) + TTC`, hide old-price/discount display, and disable add-to-cart with accessible labeling.

### 4.5 `produit.$slug.tsx` — product detail page

- Show “Prix sur demande” in place of numeric price/old price/variant prices when `priceOnRequest` is true.
- Disable add-to-cart for price-on-request; do not build a 0 DT WhatsApp message or headrest price arithmetic for such products.
- For paid products, variant prices/headrest add-on remain in the existing frontend flow using backend TTC values; keep quote/order as final authority.
- The WhatsApp message uses the displayed price; when price-on-request, show a request label instead of 0 DT.

### 4.6 `Header.tsx` — category list consumes updated `visibleStorefrontCategories`

- No change needed beyond the `visibleStorefrontCategories` update; the header automatically includes the fifth category.

### 4.7 `Summary.tsx` / `panier.tsx` / `commande.tsx` — cart and checkout

- Cart lines for price-on-request products display the request label rather than 0 DT and cannot be added through the UI.
- Any stale locally persisted cart line for a price-on-request product shows a clear unavailable/request state; checkout remains blocked by the backend 422 and the UI surfaces the server message.
- Quote/order endpoints reject zero-priced slugs with 422; the UI must surface the server message.

### 4.8 `store.tsx` / cart and checkout hooks

- Pass `priceOnRequest` through from API responses; guard add-to-cart and checkout submission when `priceOnRequest` is true.

---

## 5. Admin Product Sheet Changes

### 5.1 `ProductSheet.tsx` — remove `salePriceTtc` and TTC derivation

- Remove `salePriceTtc` from `FormState`, the `useEffect` that derives TTC from price and VAT, and the `salePriceTtc` request property.
- Label the base/variant inputs as HT (`Prix HT (DT)`), keep `TVA (%)`, and clarify that a 0 price means price-on-request.
- Display backend `priceTtc` as a read-only computed value for saved products (no client-side TTC calculation submitted or persisted).
- Let the backend 422 error for stale `salePriceTtc` submissions surface clearly during rollout.

### 5.2 Admin product list/table

- Shows the backend `priceTtc` (and HT if both are shown); update any admin type imports accordingly.

---

## 6. Verification

### 6.1 Backend tests

- **Unit `PriceCalculator`:** 19%/7%/0% rates, 49.649 DT × 19% = 59.082 DT, half-up rounding boundaries, zero price, null VAT fallback, decimal VAT hundredths.
- **Unit `StorefrontProductView`:** public TTC price/oldPrice/variants, `priceOnRequest` flag and `price = 0`, no public VAT/TTC-stored leak; admin HT fields plus computed `priceTtc`; removal of `salePriceTtc` from payloads.
- **Functional admin product create/update:** rejects `salePriceTtc` key with 422, requires VAT for price > 0, validates 0–100 with ≤2 decimals, accepts 0 price as price-on-request, persists HT + VAT only.
- **Quote/order tests:** per-unit TTC subtotal and totals consistent with public display; base zero price and zero variant price both rejected with 422; paid orders unchanged.
- **Parser/importer tests** with a small fixture dump: parsing escapes; category mapping and tree merging/depth stripping; multi-linked tie-break; duplicate collapse; matched-row preservation vs new-row defaults; idempotent rerun; dry-run writes nothing.

### 6.2 Frontend checks

- `tsc --noEmit`, ESLint on changed files, and production build.
- Playwright (existing WIP e2e setup) checks:
  - Five category tiles visible on desktop and responsive layouts, including Non classés and its listing page.
  - Price-on-request card/detail show the request label and disabled add-to-cart; paid cards still show TTC.
  - Admin product sheet has no TTC sale input; a save request contains only HT price + VAT (captured request body), and computed TTC is displayed from the response.
  - FR and AR RTL views for the price-on-request and Non classés UI.

### 6.3 Real-data verification after implementation

1. Run migration, dry-run import, review report, backup, then apply import and `app:storefront:index-search`.
2. SQL audit: 4,255 products; category counts 307 / 2 / 259 / 3,687 / 0; 266 zero-price products; no duplicate refs; no null `vat_rate` on price > 0; all imported rows `APPROVED` + `published = true`; category tree has no mapped wrapper levels and respects UI depth; two duplicate refs collapsed to `0957a00` / `0956a00`.
3. Spot-check API and DB samples: `000002` → `price_minor = 49649`, `vat_rate = 19.00`, public `price = 59082`; `002236` → `price = 0`, `priceOnRequest = true`; a preserved existing product still has its image/description/brand/specs; a new product has placeholder image, `order` stock, and brand `Zidane Énergie`.
4. Verify Meilisearch contains 4,255 indexed products and price filter/sort uses TTC values; verify quote/order endpoint rejects a zero-priced slug with 422.
5. Browser smoke in FR and AR at desktop/mobile widths: category tiles, non-classes listing, price-on-request card/detail, cart behavior, admin edit form.

---

## 7. Operational Sequence and Compatibility

1. **Deploy/run new migration** (`sale_price_ttc_minor` dropped, VAT constraint added).
2. **Deploy backend pricing/API/controller/importer code and matching frontend changes together** so the admin sheet stops sending `salePriceTtc`.
3. **Run importer dry-run**, then backup and apply importer; run search reindex.
4. **Before import**, existing rows with null VAT display via 0% fallback until the importer backfills them; the import is expected immediately after migration in the same rollout.
5. **Public API change is additive** (`priceOnRequest`); public `price` remains numeric and now consistently means backend-computed TTC. The breaking removal is the WIP `salePriceTtc` admin field, synchronized with the frontend release.

---

## 8. Scope Exclusions

- No new admin import UI or upload endpoint; import is a console command.
- No Dolibarr write-back or export; dump is the source artifact.
- No product image migration/download; new products use the placeholder image.
- No real checkout, payment, or message delivery behavior changes.
- No deletion of unrelated catalog products not present in the dump.
- No stored TTC column or database-generated price column.
- No frontend test-runner or framework addition.
- Unrelated auth, login, rate-limit, e2e infrastructure, and tooling WIP stay untouched.

---

## 9. File Summary

### New files to create:
- `src/Shared/Domain/Pricing/PriceCalculator.php`
- `migrations/Version20261216000000.php`
- `src/Catalog/Infrastructure/ReadModel/DolibarrDumpReader.php`
- `src/Catalog/Application/Command/ImportDolibarrCommand.php`
- `src/Catalog/Application/CommandHandler/ImportDolibarrCommandHandler.php`

### Files to modify (backend):
- `migrations/Version20261106000000.php` — keep unchanged (already applied)
- `src/Catalog/Infrastructure/ReadModel/StorefrontProductView.php`
- `src/Catalog/Infrastructure/ReadModel/StorefrontProductRepository.php`
- `src/Catalog/Infrastructure/Http/AdminProductController.php`
- `src/Catalog/Application/Dto/ProductDraft.php`
- `src/Catalog/Infrastructure/Persistence/DbalAdminProductStore.php`
- `src/Catalog/Infrastructure/Search/StorefrontProductSearchIndexer.php`
- `src/Shared/Application/Service/StorefrontQuoteService.php`
- `src/Cart/Application/Service/CartLinePricer.php` (if separate, inherit guard)
- `src/Shared/Infrastructure/Adapter/DbalStorefrontPricingPort.php` (if needs vat_rate)

### Files to modify (frontend):
- `src/data/catalog.ts` — fifth category, `Product` interface gains `priceOnRequest`
- `src/components/site/CategoryStrip.tsx` — allow 5 categories, `non-classes` support
- `src/components/site/ProductCard.tsx` — price-on-request display
- `src/routes/produit.$slug.tsx` — price-on-request handling
- `src/routes/panier.tsx` / `src/routes/commande.tsx` — cart/checkout guards
- `src/routes/boutique.$category.tsx` — fifth category in navigation
- `src/components/admin/ProductSheet.tsx` — remove `salePriceTtc`, HT labels, read-only `priceTtc`
- `src/lib/api/types.ts` — `priceOnRequest`, admin payload changes
- `src/lib/api/normalize.ts` — pass `priceOnRequest` through
- `src/components/site/Summary.tsx` — price-on-request handling
- `src/components/storefront/Header.tsx` — consumes updated categories (auto-includes 5th)

### Files to verify/update (tests):
- `tests/Unit/Catalog/StorefrontProductViewPricingTest.php` — update for dropped column and computed TTC
- `tests/Functional/StorefrontPricingNonExposureTest.php` — update for priceOnRequest
- `tests/Functional/AdminProductPricingWriteTest.php` — reject salePriceTtc, validate VAT
- `tests/Unit/Catalog/StorefrontProductViewPricingTest.php` — update
- `tests/Integration/Catalog/PricingColumnsMigrationTest.php` — migration guard
- `tests/Integration/Catalog/MigrationRollbackTest.php` — rollback guard
- `tests/Projection/Catalog/StorefrontProductSearchIndexerPricingTest.php` — unchanged keys
- `tests/Functional/AdminProductDecimalPriceTest.php` — decimal price validation
- Any other pricing/projection tests for dropped column and computed TTC

---