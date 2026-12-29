<?php

declare(strict_types=1);

namespace App\Tests\Builders\Ordering;

use Doctrine\DBAL\Connection;
use Symfony\Component\Uid\Uuid;

final class TrackedStorefrontProductFixture
{
    public static function create(Connection $connection, string $slug): void
    {
        $category = 'category-'.$slug;
        $connection->transactional(static function (Connection $connection) use ($slug, $category): void {
            $connection->executeStatement(
                "INSERT INTO storefront_category (slug, label, subcategories, hidden, approval_status)
                 VALUES (:slug, 'Ordering fixture', '[]', false, 'APPROVED')",
                ['slug' => $category],
            );
            $connection->executeStatement(
                "INSERT INTO storefront_product_view
                 (id, slug, name, brand, ref, category_slug, subcategory, price_minor, currency,
                  stock, stock_quantity, material, dims, image_path, rating, reviews, is_new, is_best,
                  headrest, description, variants, approval_status, published)
                 VALUES (:id, :slug, 'Ordering fixture', 'Fixture', 'Fixture', :category, '', 680000, 'TND',
                  'in', 5, '', '', '/p-bathtub.jpg', 0, 0, false, false, false, '', '[]', 'APPROVED', true)",
                ['id' => Uuid::v7()->toRfc4122(), 'slug' => $slug, 'category' => $category],
            );
            $connection->executeStatement(
                'INSERT INTO inventory_stock (product_slug, on_hand) VALUES (:slug, 5)',
                ['slug' => $slug],
            );
        });
    }

    public static function remove(Connection $connection, string $slug): void
    {
        $connection->executeStatement('DELETE FROM storefront_product_review WHERE product_slug = :slug', ['slug' => $slug]);
        $connection->executeStatement('DELETE FROM inventory_stock WHERE product_slug = :slug', ['slug' => $slug]);
        $connection->executeStatement('DELETE FROM storefront_product_view WHERE slug = :slug', ['slug' => $slug]);
        $connection->executeStatement('DELETE FROM storefront_category WHERE slug = :slug', ['slug' => 'category-'.$slug]);
    }
}
