<?php

declare(strict_types=1);

namespace App\Catalog\Application\Query;

final readonly class ListStorefrontSitemapProducts
{
    public const int LIMIT = 500;

    public function __construct(public ?string $after = null)
    {
    }
}
