<?php

declare(strict_types=1);

namespace App\Catalog\Application\Query;

use App\Shared\Application\Pagination\CursorRequest;

/**
 * One keyset page of the admin review moderation list, optionally narrowed to one status.
 */
final readonly class ListAdminReviews
{
    public const int DEFAULT_LIMIT = 20;
    public const int MAX_LIMIT = 100;

    public function __construct(
        public string $requesterId,
        public bool $requesterIsAdmin,
        public CursorRequest $cursor = new CursorRequest(self::DEFAULT_LIMIT, null, self::MAX_LIMIT),
        public ?string $status = null,
    ) {
    }
}
