<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\Http;

use App\Catalog\Application\Query\ListStorefrontSitemapProducts;
use App\Catalog\Infrastructure\ReadModel\StorefrontSitemapProductsView;
use App\Shared\Infrastructure\Http\MessengerQuery;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\Routing\Attribute\Route;

final readonly class StorefrontSitemapController
{
    public function __construct(private MessengerQuery $queries)
    {
    }

    #[Route('/api/v1/storefront/sitemap/products', name: 'storefront_sitemap_products', methods: ['GET'])]
    public function products(Request $request): JsonResponse
    {
        $after = $request->query->get('after');
        if (null !== $after && ('' === $after || strlen($after) > 255)) {
            return new JsonResponse(['error' => 'Invalid cursor.'], 400);
        }

        /** @var StorefrontSitemapProductsView $view */
        $view = $this->queries->dispatch(new ListStorefrontSitemapProducts($after));

        return new JsonResponse($view->toApi());
    }
}
