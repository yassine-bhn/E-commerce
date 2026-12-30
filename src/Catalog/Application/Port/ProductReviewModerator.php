<?php

declare(strict_types=1);

namespace App\Catalog\Application\Port;

/**
 * Changes the moderation decision of one product review and refreshes the product's public
 * rating and review count in the same transaction.
 */
interface ProductReviewModerator
{
    public function decide(string $id, string $status, string $reviewerId): void;
}
