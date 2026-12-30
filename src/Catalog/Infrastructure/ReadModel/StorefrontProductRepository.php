<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\ReadModel;

use App\Catalog\Application\Query\ListStorefrontSitemapProducts;
use App\Catalog\Application\Query\StorefrontProductFilters;
use App\Catalog\Infrastructure\Search\StorefrontProductSearchIndexer;
use App\Catalog\Infrastructure\Search\StorefrontProductSearchQuery;
use App\Shared\Application\Pagination\Page;
use App\Shared\Application\Pagination\PageRequest;
use App\Shared\Application\Port\ProductExistencePort;
use Doctrine\DBAL\ArrayParameterType;
use Doctrine\DBAL\Connection;
use Doctrine\DBAL\ParameterType;
use Meilisearch\Client;

/**
 * Meilisearch-first catalog finder with a SQL fallback (ADR-0009, ECO-008).
 *
 * The index is only trusted for what its settings can express ({@see StorefrontProductSearchQuery});
 * everything else — promotions, `newest`, an unreachable Meilisearch, or an index that reports
 * zero hits for a query-less browse while the catalog has products — is served by
 * {@see self::viaSql()} so the storefront never shows a silently empty catalog.
 */
final class StorefrontProductRepository implements ProductExistencePort
{
    private const string BRAND_EXPR = "COALESCE(NULLIF((SELECT b.parent_brand FROM storefront_brand b WHERE b.name = storefront_product_view.brand), ''), brand)";

    private const string COLUMNS = 'id, slug, name, '.self::BRAND_EXPR.' AS brand, ref, category_slug, subcategory, price_minor, old_price_minor,
        currency, stock, stock_quantity, material, dims, image_path, additional_images, rating, reviews, is_new, is_best, headrest, description, variants';

    /** Storefront projection: never selects the admin-only supplier reference or tax/HT pricing fields. */
    private const string SELECT = 'SELECT '.self::COLUMNS.' FROM storefront_product_view';

    /** Admin projection: the storefront columns plus the supplier reference and admin pricing fields. */
    private const string ADMIN_SELECT = 'SELECT '.self::COLUMNS.', supplier_reference, vat_rate, sale_price_ttc_minor, price_ht_minor FROM storefront_product_view';

    private const string SEARCH_PREDICATE = " (name ILIKE :q ESCAPE '\\' OR brand ILIKE :q ESCAPE '\\'
            OR ref ILIKE :q ESCAPE '\\' OR subcategory ILIKE :q ESCAPE '\\' OR category_slug ILIKE :q ESCAPE '\\')";

    public function __construct(
        private readonly Connection $connection,
        private readonly Client $client,
    ) {
    }

    public function browse(StorefrontProductFilters $filters, PageRequest $page): StorefrontProductPage
    {
        if (StorefrontProductSearchQuery::indexable($filters)) {
            $indexed = $this->viaIndex($filters, $page);

            if (null !== $indexed) {
                $result = $indexed->page;
                $expected = min($result->size, max(0, $result->total - $page->effectiveOffset()));

                // Stale index hits can be removed by the public visibility check in bySlugs().
                // Serve the SQL page when the index cannot supply the advertised results.
                if (($result->total > 0 || null !== $filters->q) && count($result->items) === $expected) {
                    return $indexed;
                }
            }
        }

        return $this->viaSql($filters, $page);
    }

    public function search(StorefrontProductFilters $filters, PageRequest $page): StorefrontProductPage
    {
        if (StorefrontProductSearchQuery::indexable($filters)) {
            $indexed = $this->viaIndex($filters, $page);
            if (null !== $indexed) {
                // Zero hits on a non-empty term is a valid answer: no SQL fallback (R5).
                return $indexed;
            }
        }

        return $this->viaSql($filters, $page);
    }

    public function exists(string $slug): bool
    {
        return null !== $this->bySlug($slug);
    }

    public function bySlug(string $slug): ?StorefrontProductView
    {
        $row = $this->connection->fetchAssociative(
            self::SELECT.' WHERE slug = :slug AND'.CatalogVisibility::PRODUCT_PUBLIC,
            ['slug' => $slug],
        );
        if (false === $row) {
            return null;
        }

        return StorefrontProductView::fromRow($row);
    }

    public function sitemapProducts(?string $after): StorefrontSitemapProductsView
    {
        $sql = 'SELECT slug FROM storefront_product_view WHERE '.CatalogVisibility::PRODUCT_PUBLIC;
        $params = ['limit' => ListStorefrontSitemapProducts::LIMIT + 1];
        $types = ['limit' => ParameterType::INTEGER];

        if (null !== $after) {
            $sql .= ' AND slug > :after';
            $params['after'] = $after;
            $types['after'] = ParameterType::STRING;
        }

        $slugs = array_map(strval(...), $this->connection->fetchFirstColumn($sql.' ORDER BY slug ASC LIMIT :limit', $params, $types));
        $hasMore = count($slugs) > ListStorefrontSitemapProducts::LIMIT;
        $slugs = array_slice($slugs, 0, ListStorefrontSitemapProducts::LIMIT);

        return new StorefrontSitemapProductsView($slugs, $hasMore ? $slugs[count($slugs) - 1] : null);
    }

    /**
     * spec-run-8 R15 — the Super Admin reads the record whatever its approval and publication
     * state, so the admin surface never goes through the public predicate.
     */
    public function adminBySlug(string $slug): ?StorefrontProductView
    {
        $row = $this->connection->fetchAssociative(self::ADMIN_SELECT.' WHERE slug = :slug', ['slug' => $slug]);
        if (false === $row) {
            return null;
        }

        return StorefrontProductView::fromRow($row);
    }

    private function viaIndex(StorefrontProductFilters $filters, PageRequest $page): ?StorefrontProductPage
    {
        $searchParams = [
            'sort' => StorefrontProductSearchQuery::sort($filters->sort),
            'page' => $page->effectivePage(),
            'hitsPerPage' => $page->effectiveSize(),
            'facets' => StorefrontProductSearchQuery::FACETS,
            'attributesToRetrieve' => ['slug'],
        ];

        $filter = StorefrontProductSearchQuery::filter($filters);
        if (null !== $filter) {
            $searchParams['filter'] = $filter;
        }

        try {
            $result = $this->client
                ->index(StorefrontProductSearchIndexer::INDEX_NAME)
                ->search($filters->q ?? '', $searchParams);
        } catch (\Throwable) {
            return null;
        }

        $slugs = [];
        foreach ($result->getHits() as $hit) {
            if (is_string($hit['slug'] ?? null)) {
                $slugs[] = $hit['slug'];
            }
        }

        $total = $result->getTotalHits() ?? $result->getEstimatedTotalHits() ?? 0;

        return new StorefrontProductPage(
            new Page(
                $this->bySlugs($slugs),
                $page->effectivePage(),
                $page->effectiveSize(),
                $total,
            ),
            self::normaliseFacets($result->getFacetDistribution()),
        );
    }

    /**
     * The documented facet set, always all five keys and always in the documented order,
     * so clients never depend on the engine's own iteration order.
     *
     * @param array<string, array<string, int>> $distribution
     *
     * @return array<string, array<string, int>>
     */
    private static function normaliseFacets(array $distribution): array
    {
        $facets = [];
        foreach (StorefrontProductSearchQuery::FACETS as $attribute) {
            $values = [];
            foreach ($distribution[$attribute] ?? [] as $label => $count) {
                if ('brand' === $attribute && '' === $label) {
                    continue;
                }
                $values[$label] = $count;
            }
            $facets[$attribute] = $values;
        }

        return $facets;
    }

    private function viaSql(StorefrontProductFilters $filters, PageRequest $page): StorefrontProductPage
    {
        [$where, $params, $types] = $this->sqlConditions($filters);

        $total = (int) $this->connection->fetchOne('SELECT COUNT(*) FROM storefront_product_view'.$where, $params, $types);

        $rows = $this->connection->fetchAllAssociative(
            self::SELECT.$where
            .' ORDER BY '.self::sqlOrderBy($filters->sort)
            .' LIMIT '.$page->effectiveSize()
            .' OFFSET '.$page->effectiveOffset(),
            $params,
            $types,
        );

        return new StorefrontProductPage(
            new Page(
                array_map(StorefrontProductView::fromRow(...), $rows),
                $page->effectivePage(),
                $page->effectiveSize(),
                $total,
            ),
            null,
        );
    }

    /**
     * @return array{0: string, 1: array<string, mixed>, 2: array<string, int|string|ArrayParameterType>}
     */
    /**
     * @return array{string, array<string, mixed>, array<string, ArrayParameterType|ParameterType|\Doctrine\DBAL\Types\Type|string>}
     */
    private function sqlConditions(StorefrontProductFilters $filters): array
    {
        $conditions = [CatalogVisibility::PRODUCT_PUBLIC];
        $params = [];
        $types = [];

        if (null !== $filters->q) {
            $conditions[] = self::SEARCH_PREDICATE;
            $params['q'] = '%'.self::escapeLike($filters->q).'%';
        }

        if ($filters->promotionsOnly) {
            $conditions[] = 'old_price_minor IS NOT NULL';
        }

        if (null !== $filters->categorySlug) {
            $conditions[] = 'category_slug = :category';
            $params['category'] = $filters->categorySlug;
        }

        if (null !== $filters->subcategory) {
            $leaves = $this->resolveSubcategoryLeaves($filters->categorySlug, $filters->subcategory);
            if (count($leaves) > 1) {
                $conditions[] = 'subcategory IN (:sub_leaves)';
                $params['sub_leaves'] = $leaves;
                $types['sub_leaves'] = ArrayParameterType::STRING;
            } else {
                $conditions[] = 'subcategory = :sub';
                $params['sub'] = $leaves[0];
            }
        }

        if (null !== $filters->brand) {
            $conditions[] = self::BRAND_EXPR.' = :brand';
            $params['brand'] = $filters->brand;
        }

        if (true === $filters->isNew) {
            $conditions[] = 'is_new = true';
        }

        if (false === $filters->isNew) {
            $conditions[] = 'is_new = false';
        }

        if (true === $filters->isBest) {
            $conditions[] = 'is_best = true';
        }

        if (false === $filters->isBest) {
            $conditions[] = 'is_best = false';
        }

        if (null !== $filters->priceMin) {
            $conditions[] = 'price_minor >= :price_min';
            $params['price_min'] = $filters->priceMin;
        }

        if (null !== $filters->priceMax) {
            $conditions[] = 'price_minor <= :price_max';
            $params['price_max'] = $filters->priceMax;
        }

        if (null !== $filters->material) {
            $conditions[] = 'material = :material';
            $params['material'] = $filters->material;
        }

        if (null !== $filters->stock) {
            $conditions[] = 'stock = :stock';
            $params['stock'] = $filters->stock;
        }

        return [' WHERE '.implode(' AND ', $conditions), $params, $types];
    }

    /**
     * @return list<string>
     */
    private function resolveSubcategoryLeaves(?string $categorySlug, string $subcategory): array
    {
        if (null === $categorySlug || '' === trim($categorySlug)) {
            return [$subcategory];
        }

        $raw = $this->connection->fetchOne(
            'SELECT subcategories FROM storefront_category WHERE slug = :slug',
            ['slug' => $categorySlug],
        );
        if (false === $raw || null === $raw) {
            return [$subcategory];
        }

        try {
            /** @var array<mixed, mixed> $tree */
            $tree = json_decode((string) $raw, true, 512, JSON_THROW_ON_ERROR);
        } catch (\Throwable) {
            return [$subcategory];
        }

        $node = $this->findSubcategoryNode($tree, $subcategory);
        if (null === $node) {
            return [$subcategory];
        }

        if (isset($node['children']) && is_array($node['children']) && [] !== $node['children']) {
            $leaves = $this->extractLeafLabels($node['children']);

            return [] !== $leaves ? $leaves : [$subcategory];
        }

        return [$subcategory];
    }

    /**
     * @param array<mixed, mixed> $nodes
     *
     * @return array<string, mixed>|null
     */
    private function findSubcategoryNode(array $nodes, string $label): ?array
    {
        foreach ($nodes as $node) {
            if (!is_array($node) || !isset($node['label'])) {
                continue;
            }
            if (0 === strcasecmp(trim((string) $node['label']), trim($label))) {
                return $node;
            }
            if (isset($node['children']) && is_array($node['children'])) {
                $found = $this->findSubcategoryNode($node['children'], $label);
                if (null !== $found) {
                    return $found;
                }
            }
        }

        return null;
    }

    /**
     * @param array<mixed, mixed> $nodes
     *
     * @return list<string>
     */
    private function extractLeafLabels(array $nodes): array
    {
        $leaves = [];
        foreach ($nodes as $node) {
            if (is_string($node)) {
                $leaves[] = $node;
                continue;
            }
            if (!is_array($node) || !isset($node['label'])) {
                continue;
            }
            if (isset($node['children']) && is_array($node['children']) && [] !== $node['children']) {
                array_push($leaves, ...$this->extractLeafLabels($node['children']));
            } else {
                $leaves[] = (string) $node['label'];
            }
        }

        return array_values(array_unique($leaves));
    }

    private static function sqlOrderBy(?string $sort): string
    {
        return match ($sort) {
            'price_asc' => 'price_minor ASC, slug ASC',
            'price_desc' => 'price_minor DESC, slug ASC',
            'rating' => 'rating DESC, reviews DESC, slug ASC',
            'newest' => 'is_new DESC, name ASC, slug ASC',
            default => 'name ASC, slug ASC',
        };
    }

    /**
     * @param list<string> $slugs
     *
     * @return list<StorefrontProductView>
     */
    private function bySlugs(array $slugs): array
    {
        if ([] === $slugs) {
            return [];
        }

        $rows = $this->connection->fetchAllAssociative(
            self::SELECT.' WHERE slug IN (:slugs) AND'.CatalogVisibility::PRODUCT_PUBLIC,
            ['slugs' => $slugs],
            ['slugs' => ArrayParameterType::STRING],
        );

        $bySlug = [];
        foreach ($rows as $row) {
            $view = StorefrontProductView::fromRow($row);
            $bySlug[$view->slug] = $view;
        }

        // Preserve the ranking Meilisearch returned.
        $items = [];
        foreach ($slugs as $slug) {
            if (isset($bySlug[$slug])) {
                $items[] = $bySlug[$slug];
            }
        }

        return $items;
    }

    private static function escapeLike(string $term): string
    {
        return str_replace(['\\', '%', '_'], ['\\\\', '\\%', '\\_'], $term);
    }
}
