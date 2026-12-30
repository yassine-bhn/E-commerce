<?php

declare(strict_types=1);

namespace App\Tests\Integration\Catalog;

use App\Catalog\Application\Query\ListStorefrontSitemapProducts;
use App\Catalog\Infrastructure\ReadModel\ListStorefrontSitemapProductsHandler;
use Doctrine\DBAL\Connection;
use PHPUnit\Framework\Attributes\Test;
use Symfony\Bundle\FrameworkBundle\Test\KernelTestCase;

final class StorefrontSitemapProductsTest extends KernelTestCase
{
    private Connection $connection;
    private ListStorefrontSitemapProductsHandler $handler;

    protected function setUp(): void
    {
        self::bootKernel();
        $connection = static::getContainer()->get(Connection::class);
        \assert($connection instanceof Connection);
        $this->connection = $connection;
        $this->connection->beginTransaction();
        $this->connection->executeStatement(
            "INSERT INTO storefront_category (slug, label, subcategories, hidden, approval_status)
             VALUES ('zz-seo-fixture', 'SEO fixture', '[]', false, 'APPROVED')",
        );
        $this->connection->executeStatement(
            "INSERT INTO storefront_product_view
             (id, slug, name, brand, ref, category_slug, subcategory, price_minor, currency, stock,
              material, dims, image_path, rating, reviews, description, approval_status, published)
             VALUES
             ('01929312-fa11-7000-8000-000000000001', 'zz-seo-fixture-a', 'A', 'Brand', 'A', 'zz-seo-fixture', '', 1000, 'TND', 'in', '', '', '/a.jpg', 0, 0, '', 'APPROVED', true),
             ('01929312-fa11-7000-8000-000000000002', 'zz-seo-fixture-b', 'B', 'Brand', 'B', 'zz-seo-fixture', '', 1000, 'TND', 'in', '', '', '/b.jpg', 0, 0, '', 'APPROVED', false),
             ('01929312-fa11-7000-8000-000000000003', 'zz-seo-fixture-c', 'C', 'Brand', 'C', 'zz-seo-fixture', '', 1000, 'TND', 'in', '', '', '/c.jpg', 0, 0, '', 'APPROVED', true)",
        );
        $handler = static::getContainer()->get(ListStorefrontSitemapProductsHandler::class);
        \assert($handler instanceof ListStorefrontSitemapProductsHandler);
        $this->handler = $handler;
    }

    protected function tearDown(): void
    {
        $this->connection->rollBack();
        parent::tearDown();
    }

    #[Test]
    public function itIncludesPublishedProducts(): void
    {
        $view = ($this->handler)(new ListStorefrontSitemapProducts('zz-seo-fixture-'));

        self::assertContains('zz-seo-fixture-a', $view->slugs);
    }

    #[Test]
    public function itExcludesUnpublishedProducts(): void
    {
        $view = ($this->handler)(new ListStorefrontSitemapProducts('zz-seo-fixture-'));

        self::assertNotContains('zz-seo-fixture-b', $view->slugs);
    }

    #[Test]
    public function itResumesAfterTheCursor(): void
    {
        $view = ($this->handler)(new ListStorefrontSitemapProducts('zz-seo-fixture-a'));

        self::assertSame('zz-seo-fixture-c', $view->slugs[0] ?? null);
    }
}
