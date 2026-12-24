<?php

declare(strict_types=1);

namespace App\Catalog\Application\Port;

/**
 * Links or unlinks a brand/sub-brand to its mother marque.
 */
interface BrandParentStore
{
    /**
     * Links (or unlinks when null) a brand to its mother marque and returns affected product slugs.
     *
     * @return list<string>
     */
    public function setParent(string $name, ?string $parentBrand, string $actorId, bool $actorIsSuperAdmin): array;
}
