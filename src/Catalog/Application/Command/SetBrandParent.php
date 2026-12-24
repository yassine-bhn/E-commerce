<?php

declare(strict_types=1);

namespace App\Catalog\Application\Command;

/**
 * Link or unlink a sub-brand/category (e.g. CBM) to its mother marque (e.g. NOBILIS).
 */
final readonly class SetBrandParent
{
    public function __construct(
        public string $name,
        public ?string $parentBrand,
        public string $actorId,
        public bool $actorIsSuperAdmin,
    ) {
    }
}
