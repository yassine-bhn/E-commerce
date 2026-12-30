<?php

declare(strict_types=1);

namespace App\Catalog\Application\Port;

use App\Catalog\Application\Dto\ReviewAuthorIdentity;

/**
 * The display name of a signed-in reviewer. The account name wins over anything the request sends.
 */
interface ReviewAuthorDirectory
{
    public function find(string $userId): ?ReviewAuthorIdentity;
}
