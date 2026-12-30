<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\Persistence;

use App\Catalog\Application\Port\ProductReviewModerator;
use App\Catalog\Domain\Model\ProductReviewNotFoundException;
use App\Catalog\Domain\Model\ReviewStatus;
use Doctrine\DBAL\Connection;

/**
 * Owns the moderation decision on a review and recomputes the product view's public rating and
 * review count from approved rows. Runs inside the command bus transaction boundary.
 */
final class DbalProductReviewModerator implements ProductReviewModerator
{
    public function __construct(private readonly Connection $connection)
    {
    }

    public function decide(string $id, string $status, string $reviewerId): void
    {
        if (!in_array($status, ReviewStatus::NAMES, true)) {
            throw new \InvalidArgumentException(sprintf('Unknown review status "%s".', $status));
        }

        $row = $this->connection->fetchAssociative(
            'SELECT status, product_slug FROM storefront_product_review WHERE id = :id FOR UPDATE',
            ['id' => $id],
        );

        if (false === $row) {
            throw ProductReviewNotFoundException::forId($id);
        }

        if ((string) $row['status'] === $status) {
            return;
        }

        $this->connection->executeStatement(
            'UPDATE storefront_product_review
             SET status = :status, reviewed_by = :reviewed_by, reviewed_at = CURRENT_TIMESTAMP
             WHERE id = :id',
            [
                'status' => $status,
                'reviewed_by' => $reviewerId,
                'id' => $id,
            ],
        );

        $slug = (string) $row['product_slug'];
        $this->connection->executeStatement(
            'UPDATE storefront_product_view p
             SET reviews = aggregate.approved_count, rating = aggregate.approved_average
             FROM (
                 SELECT COUNT(*)::int AS approved_count,
                        COALESCE(ROUND(AVG(rating)::numeric, 1), 0) AS approved_average
                 FROM storefront_product_review
                 WHERE product_slug = :slug_reviews AND status = :approved
             ) aggregate
             WHERE p.slug = :slug_product',
            [
                'slug_reviews' => $slug,
                'approved' => ReviewStatus::APPROVED,
                'slug_product' => $slug,
            ],
        );
    }
}
