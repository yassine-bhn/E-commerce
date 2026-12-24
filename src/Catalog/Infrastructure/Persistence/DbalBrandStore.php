<?php

declare(strict_types=1);

namespace App\Catalog\Infrastructure\Persistence;

use App\Catalog\Application\Port\BrandImageStore;
use App\Catalog\Application\Port\BrandParentStore;
use App\Catalog\Application\Port\BrandReader;
use App\Catalog\Application\Port\BrandStore;
use App\Catalog\Application\Port\CatalogAuditPort;
use App\Catalog\Application\Port\CatalogSubmissionDeleter;
use App\Catalog\Application\Port\CatalogSubmissionOwnerEditor;
use App\Catalog\Application\Service\SubmissionAccessPolicy;
use App\Catalog\Domain\Model\BrandAlreadyExistsException;
use App\Catalog\Domain\Model\BrandNotEmptyException;
use App\Catalog\Domain\Model\BrandNotFoundException;
use App\Catalog\Domain\Model\CatalogSubmissionKind;
use Doctrine\DBAL\Connection;

/**
 * solid Task 4.9 — the brand-table adapter. The rename is the one workflow write that changes a
 * record's identity: the row and every product carrying the name move together, the submission
 * follows through the submission store (the one owner of that table), and the audit entry lands
 * in the same transaction the command-bus middleware opened.
 */
final class DbalBrandStore implements BrandReader, BrandStore, BrandImageStore, BrandParentStore
{
    public function __construct(
        private Connection $connection,
        private SubmissionAccessPolicy $access,
        private CatalogSubmissionDeleter $submissionDeletions,
        private CatalogSubmissionOwnerEditor $submissions,
        private CatalogAuditPort $audit,
    ) {
    }

    public function exists(string $name): bool
    {
        return false !== $this->connection->fetchOne(
            'SELECT 1 FROM storefront_brand WHERE lower(name) = lower(:name)',
            ['name' => $name],
        );
    }

    public function countProducts(string $name): int
    {
        return (int) $this->connection->fetchOne(
            'SELECT COUNT(*) FROM storefront_product_view WHERE brand = :name',
            ['name' => $name],
        );
    }

    public function create(string $name): void
    {
        $this->connection->executeStatement('INSERT INTO storefront_brand (name) VALUES (:name)', ['name' => $name]);
    }

    public function rename(string $old, string $new, string $actorId, bool $actorIsSuperAdmin): array
    {
        $this->access->authorize(CatalogSubmissionKind::Brand, $old, $actorId, $actorIsSuperAdmin);

        $clash = $this->connection->fetchOne(
            'SELECT 1 FROM storefront_brand WHERE lower(name) = lower(:new) AND name <> :old',
            ['new' => $new, 'old' => $old],
        );
        if (false !== $clash) {
            throw BrandAlreadyExistsException::forName($new);
        }

        $renamed = $this->connection->executeStatement(
            'UPDATE storefront_brand SET name = :new WHERE name = :old',
            ['new' => $new, 'old' => $old],
        );
        if (0 === $renamed) {
            throw BrandNotFoundException::forName($old);
        }

        $this->connection->executeStatement(
            'UPDATE storefront_product_view SET brand = :new WHERE brand = :old',
            ['new' => $new, 'old' => $old],
        );

        $this->submissions->renameSubject(CatalogSubmissionKind::Brand, $old, $new, $actorId);

        $this->audit->record(
            'CATALOG_BRAND_RENAMED',
            CatalogSubmissionKind::Brand->auditTarget(),
            $new,
            $actorId,
            sprintf('Renamed from "%s".', $old),
        );

        /** @var list<string> $slugs */
        $slugs = $this->connection->fetchFirstColumn(
            'SELECT slug FROM storefront_product_view WHERE brand = :name',
            ['name' => $new],
        );

        return $slugs;
    }

    public function delete(string $name, string $actorId): void
    {
        $count = $this->connection->fetchOne(
            'SELECT COUNT(*) FROM storefront_product_view WHERE brand = :name',
            ['name' => $name],
        );
        if ((int) $count > 0) {
            throw BrandNotEmptyException::forBrand($name, (int) $count);
        }

        $deleted = $this->connection->executeStatement('DELETE FROM storefront_brand WHERE name = :name', ['name' => $name]);
        if (0 === $deleted) {
            throw BrandNotFoundException::forName($name);
        }

        // Slug (name) reuse must not inherit a previous approval (R11).
        $this->submissionDeletions->delete(CatalogSubmissionKind::Brand, $name);

        $this->audit->record(
            'CATALOG_BRAND_DELETED',
            CatalogSubmissionKind::Brand->auditTarget(),
            $name,
            $actorId,
        );
    }

    public function setImage(string $name, string $imagePath, string $actorId, bool $actorIsSuperAdmin): void
    {
        // The same gate as a rename (R10): Super Admin any brand, a regular Admin only their own
        // still-editable submission. A refusal lands here, before anything is written.
        $this->access->authorize(CatalogSubmissionKind::Brand, $name, $actorId, $actorIsSuperAdmin);

        $updated = $this->connection->executeStatement(
            'UPDATE storefront_brand SET image_path = :image WHERE name = :name',
            ['image' => $imagePath, 'name' => $name],
        );
        if (0 === $updated) {
            throw BrandNotFoundException::forName($name);
        }

        $this->audit->record(
            'CATALOG_BRAND_IMAGE_SET',
            CatalogSubmissionKind::Brand->auditTarget(),
            $name,
            $actorId,
        );
    }

    public function setParent(string $name, ?string $parentBrand, string $actorId, bool $actorIsSuperAdmin): array
    {
        $this->access->authorize(CatalogSubmissionKind::Brand, $name, $actorId, $actorIsSuperAdmin);

        $targetParent = null === $parentBrand ? null : trim($parentBrand);
        if ('' === $targetParent) {
            $targetParent = null;
        }

        if (null !== $targetParent) {
            if (strtolower($targetParent) === strtolower($name)) {
                throw new \InvalidArgumentException('A brand cannot be its own mother marque.');
            }

            $canonicalParent = $this->connection->fetchOne(
                'SELECT name FROM storefront_brand WHERE lower(name) = lower(:parent)',
                ['parent' => $targetParent],
            );
            if (!is_string($canonicalParent)) {
                throw BrandNotFoundException::forName($targetParent);
            }
            $targetParent = $canonicalParent;
        }

        $updated = $this->connection->executeStatement(
            'UPDATE storefront_brand SET parent_brand = :parent WHERE name = :name',
            ['parent' => $targetParent, 'name' => $name],
        );
        if (0 === $updated) {
            throw BrandNotFoundException::forName($name);
        }

        $this->audit->record(
            'CATALOG_BRAND_PARENT_SET',
            CatalogSubmissionKind::Brand->auditTarget(),
            $name,
            $actorId,
            null === $targetParent ? 'Cleared mother marque.' : sprintf('Set mother marque to "%s".', $targetParent),
        );

        /** @var list<string> $slugs */
        $slugs = $this->connection->fetchFirstColumn(
            'SELECT slug FROM storefront_product_view WHERE brand = :name',
            ['name' => $name],
        );

        return $slugs;
    }

    public function removeImage(string $name, string $actorId, bool $actorIsSuperAdmin): void
    {
        $this->access->authorize(CatalogSubmissionKind::Brand, $name, $actorId, $actorIsSuperAdmin);

        // Nulling an already-null reference still matches the row: the removal is idempotent (R6).
        $updated = $this->connection->executeStatement(
            'UPDATE storefront_brand SET image_path = NULL WHERE name = :name',
            ['name' => $name],
        );
        if (0 === $updated) {
            throw BrandNotFoundException::forName($name);
        }

        $this->audit->record(
            'CATALOG_BRAND_IMAGE_REMOVED',
            CatalogSubmissionKind::Brand->auditTarget(),
            $name,
            $actorId,
        );
    }
}
