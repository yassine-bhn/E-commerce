<?php

declare(strict_types=1);

namespace App\Catalog\Application\Command;

final readonly class ApproveProductReview
{
    public function __construct(
        public string $id,
        public string $reviewerId,
    ) {
    }
}
