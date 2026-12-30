<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\ReadModel;

use App\Catalog\Application\Query\ListStorefrontSitemapProducts;
use Symfony\Component\Messenger\Attribute\AsMessageHandler;

#[AsMessageHandler(bus: 'query.bus')]
final readonly class ListStorefrontSitemapProductsHandler
{
    public function __construct(private StorefrontProductRepository $products)
    {
    }

    public function __invoke(ListStorefrontSitemapProducts $query): StorefrontSitemapProductsView
    {
        return $this->products->sitemapProducts($query->after);
    }
}
