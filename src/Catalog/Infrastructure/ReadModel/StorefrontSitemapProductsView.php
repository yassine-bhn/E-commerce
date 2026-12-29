<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\ReadModel;

final readonly class StorefrontSitemapProductsView
{
    /** @param list<string> $slugs */
    public function __construct(public array $slugs, public ?string $nextCursor)
    {
    }

    /** @return array{slugs: list<string>, nextCursor: ?string} */
    public function toApi(): array
    {
        return ['slugs' => $this->slugs, 'nextCursor' => $this->nextCursor];
    }
}
