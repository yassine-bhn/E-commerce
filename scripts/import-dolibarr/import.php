<?php

declare(strict_types=1);

/**
 * Import the Dolibarr dump manifest into storefront_product_view.
 *
 * De-duplication key is the Dolibarr internal ref (= storefront ref):
 * rows already present are updated (prices/VAT/stock refreshed from
 * the dump unless the dump price is missing; descriptive fields and
 * images only fill gaps, slug/category/publication state preserved),
 * missing refs are inserted as PENDING_APPROVAL / published=false,
 * following the import-cbm / import-sopal precedent. Idempotent:
 * re-running updates instead of duplicating, keyed on ref.
 * Money convention matches the previous importers: price_minor and
 * price_ht_minor hold the HT amount in millimes, sale_price_ttc_minor
 * the TTC amount (see match.py / README).
 */

$input = $argv[1] ?? getenv('IMPORT_JSON') ?: '/app/scripts/import-dolibarr/out/manifest.json';
$batchSize = (int) (getenv('IMPORT_BATCH_SIZE') ?: 200);
$dryRun = (bool) getenv('DRY_RUN');

if (!is_readable($input)) {
    fwrite(STDERR, "Cannot read input: {$input}\n");
    exit(1);
}
$rows = json_decode((string) file_get_contents($input), true, 512, JSON_THROW_ON_ERROR);
if (!is_array($rows)) {
    fwrite(STDERR, "Invalid JSON\n");
    exit(1);
}

$host = getenv('DB_HOST') ?: 'database';
$port = getenv('DB_PORT') ?: '5432';
$db = getenv('DB_NAME') ?: 'app';
$user = getenv('DB_USER') ?: 'app';
$pass = getenv('DB_PASS') ?: 'app';

$pdo = new PDO("pgsql:host={$host};port={$port};dbname={$db}", $user, $pass, [
    PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
    PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
]);

/** Decimal DT string -> millimes, rounding half-up beyond 3 decimals. */
function toMillimes(string $dec): ?int
{
    $dec = trim($dec);
    if ('' === $dec) {
        return null;
    }
    $neg = str_starts_with($dec, '-');
    $dec = ltrim($dec, '+-');
    if (!preg_match('/^\d+(\.\d+)?$/', $dec)) {
        return null;
    }
    [$whole, $frac] = array_pad(explode('.', $dec, 2), 2, '');
    $millimes = (int) str_pad(substr($frac, 0, 3), 3, '0');
    if (isset($frac[3]) && $frac[3] >= '5') {
        ++$millimes;
        if ($millimes >= 1000) {
            $millimes -= 1000;
            ++$whole;
        }
    }
    $value = (int) $whole * 1000 + $millimes;

    return $neg ? -$value : $value;
}

function slugUnique(PDO $pdo, string $base): string
{
    $slug = $base;
    $i = 2;
    while (true) {
        $st = $pdo->prepare('SELECT 1 FROM storefront_product_view WHERE slug = :s');
        $st->execute([':s' => $slug]);
        if (!$st->fetch()) {
            return $slug;
        }
        $slug = $base.'-'.$i;
        ++$i;
    }
}

function jsonOrEmpty(mixed $value, string $fallback): string
{
    $json = json_encode($value, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    if (false === $json) {
        throw new RuntimeException('Cannot encode JSON field');
    }

    return $json;
}

$actor = getenv('IMPORT_ACTOR') ?: 'system:dolibarr-import';
$total = count($rows);
$inserted = $updated = $dryInserted = $dryUpdated = 0;
$batches = array_chunk($rows, $batchSize);

foreach ($batches as $bi => $batch) {
    $pdo->beginTransaction();
    try {
        foreach ($batch as $row) {
            $ref = trim((string) ($row['ref'] ?? ''));
            $name = (string) ($row['name'] ?? '');
            $cat = (string) ($row['category_slug'] ?? '');
            $sub = (string) ($row['subcategory'] ?? '');
            if ('' === $ref || '' === $name || '' === $cat) {
                throw new RuntimeException("Missing required field for {$ref}");
            }

            $priceMissing = (bool) ($row['price_missing'] ?? false);
            $priceHtMinor = toMillimes((string) ($row['price_ht_dec'] ?? ''));
            $priceTtcMinor = toMillimes((string) ($row['price_ttc_dec'] ?? ''));
            if (!$priceMissing && (null === $priceHtMinor || null === $priceTtcMinor)) {
                throw new RuntimeException("Bad price for {$ref}");
            }
            $priceHtMinor ??= 0;
            $priceTtcMinor ??= $priceHtMinor;
            $vatRate = trim((string) ($row['vat_rate_dec'] ?? ''));
            $vatRate = '' === $vatRate ? null : $vatRate;
            $stockQty = $row['stock_qty'] ?? null;
            $stockQty = null === $stockQty ? null : (int) $stockQty;
            $stock = (null !== $stockQty && $stockQty > 0) ? 'in' : 'out';
            $ean = $row['ean'] ?? null;
            $ean = (null !== $ean && '' !== trim((string) $ean)) ? trim((string) $ean) : null;
            $supplierRef = $row['supplier_reference'] ?? null;
            $supplierRef = (null !== $supplierRef && '' !== trim((string) $supplierRef)) ? trim((string) $supplierRef) : null;
            $brand = (string) ($row['brand'] ?? '');
            $description = (string) ($row['description'] ?? '');
            $imagePath = (string) ($row['image_path'] ?? '');
            $imagesJson = jsonOrEmpty(array_values($row['images'] ?? []), '[]');
            $additionalJson = jsonOrEmpty(array_values($row['additional_images'] ?? []), '[]');
            $colorsJson = jsonOrEmpty(array_values($row['colors'] ?? []), '[]');
            $attributesJson = jsonOrEmpty((object) ($row['attributes'] ?? []), '{}');
            $characteristicsJson = jsonOrEmpty(array_values($row['characteristics'] ?? []), '[]');
            $labels = array_values($row['labels'] ?? []);
            $technicalDataJson = jsonOrEmpty([
                'attributes' => (object) ($row['attributes'] ?? []),
                'colors' => array_values($row['colors'] ?? []),
                'labels' => $labels,
                'supplier' => $row['match_supplier'] ?? null,
                'folder' => $row['match_folder'] ?? null,
            ], '{}');

            // Existing rows are looked up by Dolibarr ref (primary key of
            // this import); duplicate refs in target are all updated.
            $st = $pdo->prepare('SELECT slug, brand, supplier_reference, price_minor, price_ht_minor, sale_price_ttc_minor, stock, stock_quantity, ean, description, image_path, images, additional_images, material, dims FROM storefront_product_view WHERE ref = :ref');
            $st->execute([':ref' => $ref]);
            $existing = $st->fetchAll();

            if ([] !== $existing) {
                foreach ($existing as $ex) {
                    if ($dryRun) {
                        ++$dryUpdated;
                    } else {
                        ++$updated;
                    }
                    if ($dryRun) {
                        continue;
                    }
                    $sql = "UPDATE storefront_product_view SET
                        brand = :brand, supplier_reference = :sr,
                        price_minor = :price, price_ht_minor = :price_ht,
                        sale_price_ttc_minor = :sale_ttc, vat_rate = :vat_rate,
                        stock = :stock, stock_quantity = :sq, ean = :ean,
                        description = :description, image_path = :image,
                        images = :images, additional_images = :additional,
                        material = :material, dims = :dims
                      WHERE slug = :slug";
                    $st = $pdo->prepare($sql);
                    $st->execute([
                        ':brand' => '' !== trim((string) $ex['brand']) ? $ex['brand'] : $brand,
                        ':sr' => $ex['supplier_reference'] ?? $supplierRef,
                        ':price' => $priceMissing ? (int) $ex['price_minor'] : $priceHtMinor,
                        ':price_ht' => $priceMissing
                            ? (null !== $ex['price_ht_minor'] ? (int) $ex['price_ht_minor'] : $priceHtMinor)
                            : $priceHtMinor,
                        ':sale_ttc' => $priceMissing
                            ? (null !== $ex['sale_price_ttc_minor'] ? (int) $ex['sale_price_ttc_minor'] : $priceTtcMinor)
                            : $priceTtcMinor,
                        ':vat_rate' => $vatRate,
                        ':stock' => $stock,
                        ':sq' => $stockQty,
                        ':ean' => $ean ?? $ex['ean'],
                        ':description' => '' !== trim((string) $ex['description']) ? $ex['description'] : $description,
                        ':image' => '' !== trim((string) $ex['image_path']) ? $ex['image_path'] : $imagePath,
                        ':images' => '' !== trim((string) $ex['image_path']) ? $ex['images'] : $imagesJson,
                        ':additional' => '' !== trim((string) $ex['image_path']) ? $ex['additional_images'] : $additionalJson,
                        ':material' => '' !== trim((string) $ex['material']) ? $ex['material'] : (string) ($row['material'] ?? ''),
                        ':dims' => '' !== trim((string) $ex['dims']) ? $ex['dims'] : (string) ($row['dims'] ?? ''),
                        ':slug' => $ex['slug'],
                    ]);
                    if (null !== $stockQty) {
                        $st = $pdo->prepare('INSERT INTO inventory_stock (product_slug, on_hand, reserved, updated_at) VALUES (:slug, :qty, 0, now()) ON CONFLICT (product_slug) DO UPDATE SET on_hand = EXCLUDED.on_hand, updated_at = now()');
                        $st->execute([':slug' => $ex['slug'], ':qty' => $stockQty]);
                    }
                    $st = $pdo->prepare("INSERT INTO catalog_audit_log (id, action, target_type, target_slug, actor_id, reason, created_at) VALUES (gen_random_uuid(), 'DOLIBARR_CATALOG_UPDATED', 'product', :slug, :actor, :reason, now())");
                    $st->execute([':slug' => $ex['slug'], ':actor' => $actor, ':reason' => "Dolibarr ref {$ref}"]);
                }
                continue;
            }

            if ($dryRun) {
                ++$dryInserted;
            } else {
                ++$inserted;
            }
            if ($dryRun) {
                continue;
            }

            $slugBase = (string) ($row['slug'] ?? '');
            if ('' === $slugBase) {
                $slugBase = 'product-'.($ref ?: 'x');
            }
            $slug = slugUnique($pdo, $slugBase);

            $sql = "INSERT INTO storefront_product_view (
                id, slug, name, brand, ref, supplier_reference, category_slug, subcategory,
                price_minor, old_price_minor, currency, stock, material, dims, image_path,
                rating, reviews, is_new, is_best, headrest, description, variants,
                stock_quantity, approval_status, submitted_by, submitted_at, reviewed_by,
                reviewed_at, rejection_reason, published, images, categories, colors,
                attributes, ean, weight, dimensions, downloads, videos, compatible_products,
                characteristics, technical_info, technical_data, additional_images,
                vat_rate, sale_price_ttc_minor, price_ht_minor
            ) VALUES (
                gen_random_uuid(), :slug, :name, :brand, :ref, :sr, :cat, :sub,
                :price, NULL, 'TND', :stock, :material, :dims, :image, 0, 0, true, false, false, :description,
                '[]'::json, :sq, 'PENDING_APPROVAL', :actor, now(), NULL, NULL, NULL,
                false, :images, '[]'::json, :colors, :attributes, :ean, NULL, NULL,
                '[]'::json, '[]'::json, '[]'::json, :characteristics, :tech_info, :tech_data, :additional,
                :vat_rate, :sale_ttc, :price_ht
            )";
            $st = $pdo->prepare($sql);
            $st->execute([
                ':slug' => $slug,
                ':name' => $name,
                ':brand' => $brand,
                ':ref' => $ref,
                ':sr' => $supplierRef,
                ':cat' => $cat,
                ':sub' => $sub,
                ':price' => $priceHtMinor,
                ':price_ht' => $priceHtMinor,
                ':sale_ttc' => $priceTtcMinor,
                ':vat_rate' => $vatRate,
                ':stock' => $stock,
                ':sq' => $stockQty,
                ':ean' => $ean,
                ':material' => (string) ($row['material'] ?? ''),
                ':dims' => (string) ($row['dims'] ?? ''),
                ':image' => $imagePath,
                ':description' => $description,
                ':tech_info' => (string) ($row['technical_info'] ?? $description),
                ':images' => $imagesJson,
                ':additional' => $additionalJson,
                ':colors' => $colorsJson,
                ':attributes' => $attributesJson,
                ':characteristics' => $characteristicsJson,
                ':tech_data' => $technicalDataJson,
                ':actor' => $actor,
            ]);

            if (null !== $stockQty) {
                $st = $pdo->prepare('INSERT INTO inventory_stock (product_slug, on_hand, reserved, updated_at) VALUES (:slug, :qty, 0, now()) ON CONFLICT (product_slug) DO UPDATE SET on_hand = EXCLUDED.on_hand, updated_at = now()');
                $st->execute([':slug' => $slug, ':qty' => $stockQty]);
            }
            $st = $pdo->prepare("INSERT INTO catalog_submission (kind, slug, approval_status, submitted_by, submitted_at, reviewed_by, reviewed_at, rejection_reason, updated_at) VALUES ('products', :slug, 'PENDING_APPROVAL', :actor, now(), NULL, NULL, NULL, now()) ON CONFLICT (kind, slug) DO NOTHING");
            $st->execute([':slug' => $slug, ':actor' => $actor]);
            $st = $pdo->prepare("INSERT INTO catalog_audit_log (id, action, target_type, target_slug, actor_id, reason, created_at) VALUES (gen_random_uuid(), 'DOLIBARR_CATALOG_IMPORTED', 'product', :slug, :actor, :reason, now())");
            $st->execute([':slug' => $slug, ':actor' => $actor, ':reason' => "Dolibarr ref {$ref}"]);
        }
        if (!$dryRun) {
            $pdo->commit();
        } else {
            $pdo->rollBack();
        }
        echo 'Batch '.($bi + 1)." done (".count($batch)." rows)\n";
    } catch (Throwable $e) {
        $pdo->rollBack();
        fwrite(STDERR, "Batch failed: ".$e->getMessage()."\n");
        exit(1);
    }
}

if ($dryRun) {
    echo "DRY RUN: would insert {$dryInserted}, would update {$dryUpdated} existing rows, out of {$total} manifest rows.\n";
} else {
    echo "Imported {$inserted} new, updated {$updated} existing rows, out of {$total} manifest rows.\n";
}
