<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\ReadModel;

use App\Catalog\Application\Query\ListAdminReviews;
use App\Catalog\Domain\Model\ReviewStatus;
use App\Shared\Application\Pagination\Cursor;
use App\Shared\Application\Pagination\CursorPage;
use App\Shared\Application\Pagination\TimestampCursor;
use Doctrine\DBAL\Connection;
use Symfony\Component\Messenger\Attribute\AsMessageHandler;
use Symfony\Component\Security\Core\Exception\AccessDeniedException;

/**
 * DBAL-only admin review list with an optional status filter and keyset cursor pagination.
 * Authorization is enforced inside the query, like every other back-office read (QRY-004).
 */
#[AsMessageHandler(bus: 'query.bus')]
final class ListAdminReviewsHandler
{
    private const string ADMIN_ROLES = "'ROLE_ADMIN', 'ROLE_SUPER_ADMIN'";

    private const string REQUESTER_GUARD = 'EXISTS (
            SELECT 1 FROM customer_profile requester_account
            WHERE requester_account.id = :requester
              AND requester_account.role IN ('.self::ADMIN_ROLES.')
              AND requester_account.status != \'banned\'
        )';

    public function __construct(private readonly Connection $connection)
    {
    }

    public function __invoke(ListAdminReviews $query): CursorPage
    {
        if (!$query->requesterIsAdmin) {
            throw new AccessDeniedException('Reading product reviews requires a back-office role.');
        }

        $limit = $query->cursor->effectiveLimit();
        $conditions = [self::REQUESTER_GUARD];
        $params = ['requester' => $query->requesterId];

        if (null !== $query->status && 'all' !== $query->status) {
            if (in_array($query->status, ReviewStatus::NAMES, true)) {
                $conditions[] = 'r.status = :status';
                $params['status'] = $query->status;
            } else {
                $conditions[] = '1 = 0';
            }
        }

        $cursor = TimestampCursor::decode($query->cursor->rawCursor());
        if (null !== $cursor) {
            $conditions[] = '(r.created_at, r.id) < (CAST(:cursor_key AS timestamptz), CAST(:cursor_id AS uuid))';
            $params['cursor_key'] = $cursor['key'];
            $params['cursor_id'] = $cursor['id'];
        }

        /** @var list<array<string, mixed>> $rows */
        $rows = $this->connection->fetchAllAssociative(
            'SELECT r.id, r.product_slug,
                    COALESCE(NULLIF(btrim(p.name), \'\'), r.product_slug) AS product_name,
                    p.category_slug,
                    COALESCE(NULLIF(btrim(c.label), \'\'), p.category_slug) AS category_label,
                    p.subcategory, p.image_path, p.additional_images,
                    r.author_name, (r.author_user_id IS NOT NULL) AS is_account,
                    r.rating, r.comment, r.created_at, r.status, r.reviewed_by, r.reviewed_at
             FROM storefront_product_review r
             LEFT JOIN storefront_product_view p ON p.slug = r.product_slug
             LEFT JOIN storefront_category c ON c.slug = p.category_slug
             WHERE '.implode(' AND ', $conditions).'
             ORDER BY r.created_at DESC, r.id DESC
             LIMIT '.($limit + 1),
            $params,
        );

        $hasMore = count($rows) > $limit;
        if ($hasMore) {
            $rows = array_slice($rows, 0, $limit);
        }

        $nextCursor = null;
        if ($hasMore && [] !== $rows) {
            $last = $rows[array_key_last($rows)];
            $nextCursor = Cursor::encode((string) $last['created_at'], (string) $last['id']);
        }

        return new CursorPage(
            array_map(static fn (array $row): array => [
                'id' => (string) $row['id'],
                'productSlug' => (string) $row['product_slug'],
                'productName' => (string) $row['product_name'],
                'productCategory' => self::optionalText($row['category_label'] ?? null),
                'productCategorySlug' => self::optionalText($row['category_slug'] ?? null),
                'productSubcategory' => self::optionalText($row['subcategory'] ?? null),
                'productImages' => self::productImages($row['image_path'] ?? null, $row['additional_images'] ?? null),
                'author' => (string) $row['author_name'],
                'authorType' => (bool) $row['is_account'] ? 'account' : 'guest',
                'rating' => (int) $row['rating'],
                'comment' => (string) $row['comment'],
                'date' => self::moment((string) $row['created_at']),
                'status' => (string) $row['status'],
                'reviewedBy' => null === $row['reviewed_by'] ? null : (string) $row['reviewed_by'],
                'reviewedAt' => null === $row['reviewed_at'] ? null : self::moment((string) $row['reviewed_at']),
            ], $rows),
            $limit,
            $hasMore,
            $nextCursor,
        );
    }

    private static function optionalText(mixed $value): ?string
    {
        return is_string($value) && '' !== trim($value) ? $value : null;
    }

    private static function moment(string $value): string
    {
        try {
            return (new \DateTimeImmutable($value))->format(\DATE_ATOM);
        } catch (\Exception) {
            return $value;
        }
    }

    /** @return list<string> */
    private static function productImages(mixed $primary, mixed $additional): array
    {
        $images = [];
        $primary = self::optionalText($primary);
        if (null !== $primary) {
            $images[] = $primary;
        }

        if (is_string($additional) && '' !== $additional) {
            $decoded = json_decode($additional, true);
            $additional = is_array($decoded) ? $decoded : [];
        }
        if (is_array($additional)) {
            foreach ($additional as $image) {
                $image = self::optionalText($image);
                if (null !== $image && !in_array($image, $images, true)) {
                    $images[] = $image;
                }
            }
        }

        return $images;
    }
}
