<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\Persistence;

use App\Catalog\Application\Dto\ReviewAuthorIdentity;
use App\Catalog\Application\Port\ReviewAuthorDirectory;
use Doctrine\DBAL\Connection;

/**
 * Reads the public display identity of a signed-in reviewer from the account profile.
 */
final class DbalReviewAuthorDirectory implements ReviewAuthorDirectory
{
    public function __construct(private readonly Connection $connection)
    {
    }

    public function find(string $userId): ?ReviewAuthorIdentity
    {
        $row = $this->connection->fetchAssociative(
            'SELECT name, email FROM customer_profile WHERE id = :id',
            ['id' => $userId],
        );

        if (false === $row) {
            return null;
        }

        return new ReviewAuthorIdentity(
            (string) ($row['name'] ?? ''),
            (string) ($row['email'] ?? ''),
        );
    }
}
